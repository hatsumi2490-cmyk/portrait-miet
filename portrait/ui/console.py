"""Консольный интерфейс опроса с поддержкой ролей Администратора и Пользователя.

Только показывает вопросы и передаёт действия пользователя в движок.
Подсчёт баллов, порядок вопросов и проверка ответов — в ядре.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from portrait.core.auth import AuthError, AuthManager, UserAccount
from portrait.core.collector import collect, to_text
from portrait.core.engine import SurveySession
from portrait.core.errors import InvalidAnswerError, SessionError, SourceError
from portrait.core.models import Answer, Question, QuestionType
from portrait.sources.json_source import JsonSource

InputFn = Callable[[str], str]
PrintFn = Callable[..., None]

CMD_BACK = "н"
CMD_FINISH = "з"
CMD_HELP = "?"

HELP_TEXT = (
    "Как отвечать: введите номер варианта, число или текст — в зависимости от вопроса.\n"
    f"Команды: {CMD_BACK} — назад к предыдущему вопросу, {CMD_HELP} — помощь.\n"
    f"Команда {CMD_FINISH} — завершить опрос — станет доступна, когда будут пройдены все методики."
)

SEPARATOR = "=" * 60


def format_answer(question: Question, answer: Answer) -> str:
    """Как показать уже данный ответ: «2 — Затрудняюсь ответить», «пропущен», «5»."""
    if answer.skipped:
        return "пропущен"
    for number, option in enumerate(question.options, start=1):
        if option.value == answer.value:
            return f"{number} — {option.label}"
    return str(answer.value)


def show_method_header(number: int, total: int, instruction: str, print_fn: PrintFn) -> None:
    """Печатает заголовок методики: номер и инструкцию (без названия методики — по ТЗ)."""
    print_fn("")
    print_fn(SEPARATOR)
    print_fn(f"Методика {number} из {total}")
    if instruction:
        print_fn("")
        print_fn("Инструкция:")
        print_fn(instruction)
    print_fn(SEPARATOR)


def show_question(question: Question, number: int, total: int,
                  previous: Answer | None, print_fn: PrintFn, overall: str = "") -> None:
    """Печатает вопрос: номер, текст, варианты и подсказку, как отвечать."""
    print_fn("")
    print_fn(f"Вопрос {number} из {total}{overall}")
    print_fn(question.text)
    if question.options:
        for option_number, option in enumerate(question.options, start=1):
            print_fn(f"  {option_number}) {option.label}")
    elif question.type == QuestionType.NUMBER:
        print_fn("  (введите число)")
    else:
        print_fn("  (введите ответ текстом)")
    if previous is not None:
        print_fn(f"  Ваш прежний ответ: {format_answer(question, previous)} — введите ответ заново")


def parse_answer(question: Question, text: str) -> int | float | str:
    """Переводит введённую строку в значение ответа."""
    if question.options:
        if not text.isdigit() or not 1 <= int(text) <= len(question.options):
            raise InvalidAnswerError(f"Введите номер варианта от 1 до {len(question.options)}")
        return question.options[int(text) - 1].value

    if question.type == QuestionType.NUMBER:
        try:
            number = float(text.replace(",", "."))
        except ValueError:
            raise InvalidAnswerError("Нужно ввести число, например 5 или 2,5") from None
        return int(number) if number.is_integer() else number

    return text


def run_survey(session: SurveySession, input_fn: InputFn = input, print_fn: PrintFn = print) -> bool:
    """Проводит пользователя по всем выбранным методикам."""
    print_fn(HELP_TEXT)
    shown_method = None

    while True:
        if session.is_finished():
            print_fn("")
            print_fn(SEPARATOR)
            print_fn("Все методики пройдены.")
            print_fn(f"{CMD_FINISH} — завершить опрос и получить результат, "
                     f"{CMD_BACK} — вернуться к последнему вопросу")
            print_fn(SEPARATOR)
            shown_method = None
        else:
            question = session.current_question()
            method_progress = session.method_progress()
            if question.method_id != shown_method:
                shown_method = question.method_id
                show_method_header(method_progress.number, method_progress.total,
                                   session.current_method().instruction, print_fn)
            progress = session.progress()
            show_question(question, method_progress.question_number, method_progress.question_total,
                          session.current_answer(), print_fn,
                          overall=f"   (всего: {progress.number} из {progress.total})")

        try:
            text = input_fn("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print_fn("")
            print_fn("Опрос прерван.")
            return False

        command = text.lower()
        try:
            if command == CMD_FINISH:
                if not session.is_finished():
                    raise SessionError("Завершить опрос можно только после того, как пройдены все методики")
                return True
            elif command == CMD_BACK:
                session.back()
            elif command == CMD_HELP:
                print_fn(HELP_TEXT)
            elif session.is_finished():
                print_fn(f"! Введите {CMD_FINISH}, чтобы завершить опрос, или {CMD_BACK}, чтобы вернуться назад")
            elif not text:
                print_fn(f"! Введите ответ или команду ({CMD_HELP} — помощь)")
            else:
                session.answer(parse_answer(session.current_question(), text))
        except (InvalidAnswerError, SessionError) as error:
            print_fn(f"! {error}")


def select_two_methods(all_methods: list, input_fn: InputFn, print_fn: PrintFn) -> list:
    """Предлагает пользователю выбрать ровно 2 методики из списка."""
    print_fn("")
    print_fn(SEPARATOR)
    print_fn("Доступные методики (выберите ровно 2 номера через пробел или запятую):")
    for idx, method in enumerate(all_methods, start=1):
        print_fn(f"  {idx}. {method.name} ({method.id})")
    print_fn(SEPARATOR)

    while True:
        raw = input_fn("Введите 2 номера методик (например, 1 5): ").strip()
        parts = [p.strip() for p in raw.replace(",", " ").split() if p.strip()]
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            print_fn("! Нужно указать ровно 2 разных номера методики.")
            continue

        first, second = int(parts[0]), int(parts[1])
        if first == second:
            print_fn("! Выберите две разные методики.")
            continue
        if not (1 <= first <= len(all_methods) and 1 <= second <= len(all_methods)):
            print_fn(f"! Номера должны быть от 1 до {len(all_methods)}.")
            continue

        return [all_methods[first - 1], all_methods[second - 1]]


def run_admin_menu(admin: UserAccount, auth: AuthManager,
                   input_fn: InputFn, print_fn: PrintFn) -> int:
    """Меню администратора: смена пароля, создание пользователей, просмотр отчётов."""
    while True:
        print_fn("")
        print_fn(SEPARATOR)
        print_fn(f"ПАНЕЛЬ АДМИНИСТРАТОРА ({admin.login})")
        print_fn("  1 — Создать нового пользователя (логин и пароль)")
        print_fn("  2 — Изменить пароль администратора (не более 12 символов)")
        print_fn("  3 — Список пользователей и файл ответов для Excel")
        print_fn("  0 — Выйти из программы")
        print_fn(SEPARATOR)

        try:
            choice = input_fn("Выберите действие: ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0

        if choice == "1":
            login = input_fn("Придумайте логин для пользователя: ").strip()
            password = input_fn("Придумайте пароль (до 12 символов): ").strip()
            try:
                auth.create_user(login, password)
                print_fn(f"Пользователь «{login}» успешно создан.")
            except AuthError as error:
                print_fn(f"! Ошибка: {error}")

        elif choice == "2":
            new_pass = input_fn("Введите новый пароль администратора (до 12 символов): ").strip()
            try:
                auth.change_admin_password(admin.login, new_pass)
                print_fn("Пароль администратора успешно изменён.")
            except AuthError as error:
                print_fn(f"! Ошибка: {error}")

        elif choice == "3":
            users = auth.list_users()
            print_fn(f"Созданные пользователи ({len(users)}): {', '.join(users) if users else 'пока нет'}")
            excel_file = auth.results_dir / "all_results_excel.csv"
            if excel_file.exists():
                print_fn(f"Таблица с ответами для Excel сохранена здесь: {excel_file.resolve()}")
            else:
                print_fn("Ответов пользователей пока нет (файл для Excel создастся после первого прохождения).")

        elif choice == "0":
            return 0
        else:
            print_fn("! Неизвестная команда. Введите 1, 2, 3 или 0.")


def run(methods_folder: str | Path | None = None, out_path: str | Path = "portrait.json",
        respondent_id: str | None = None,
        input_fn: InputFn = input, print_fn: PrintFn = print) -> int:
    """Полный сценарий: выбор роли и вход → работа админа или опрос по 2 методикам."""
    auth = AuthManager()

    print_fn(SEPARATOR)
    print_fn("ПОРТРЕТ ЛИЧНОСТИ — Вход в систему")
    print_fn("  1 — Войти как Администратор")
    print_fn("  2 — Войти как Пользователь")
    print_fn(SEPARATOR)

    try:
        role_choice = input_fn("Выберите роль (1 или 2): ").strip()
    except (EOFError, KeyboardInterrupt):
        return 1

    if role_choice not in ("1", "2"):
        print_fn("! Нужно выбрать 1 (Администратор) или 2 (Пользователь).")
        return 1

    expected_role = "admin" if role_choice == "1" else "user"
    if expected_role == "admin":
        print_fn("(Подсказка для первого запуска: логин admin, пароль admin)")

    try:
        login = input_fn("Логин: ").strip()
        password = input_fn("Пароль: ").strip()
    except (EOFError, KeyboardInterrupt):
        return 1

    try:
        account = auth.authenticate(login, password, expected_role=expected_role)
    except AuthError as error:
        print_fn(f"! Ошибка входа: {error}")
        return 1

    if account.role == "admin":
        return run_admin_menu(account, auth, input_fn, print_fn)

    try:
        source = JsonSource(methods_folder) if methods_folder is not None else JsonSource()
        all_methods = source.load_methods()
    except SourceError as error:
        print_fn(f"Не удалось загрузить методики: {error}")
        return 1

    selected_methods = select_two_methods(all_methods, input_fn, print_fn)

    try:
        session = SurveySession(selected_methods)
    except SessionError as error:
        print_fn(f"Ошибка запуска опроса: {error}")
        return 1

    print_fn("")
    print_fn(f"Добро пожаловать, {account.login}! Выбрано методик: 2, вопросов: {session.progress().total}")

    if not run_survey(session, input_fn, print_fn):
        print_fn("Результат не сохранён: опрос нужно пройти до конца.")
        return 1

    effective_respondent = respondent_id or account.login
    portrait = collect(session.finish(), effective_respondent)

    saved_path = auth.save_user_result(account.login, portrait)
    try:
        Path(out_path).write_text(portrait.to_json() + "\n", encoding="utf-8")
    except OSError as error:
        print_fn("")
        print_fn(f"Не удалось сохранить результат в {out_path}: {error}")
        return 1

    print_fn("")
    print_fn(f"Опрос завершён! Данные сохранены ({saved_path}).")
    try:
        show_res = input_fn("Хотите посмотреть свои результаты прямо сейчас? (д/н): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        show_res = "н"

    if show_res in ("д", "да", "y", "yes"):
        print_fn("")
        print_fn(to_text(portrait))

    return 0
