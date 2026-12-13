"""Локальный веб-интерфейс модуля «Портрет личности» на стандартной библиотеке.

Запуск:
    python -m portrait.web.app
"""

from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import urllib.parse
import uuid

from portrait.core.auth import AuthError, AuthManager
from portrait.core.collector import collect, to_text
from portrait.core.engine import SurveySession
from portrait.core.errors import InvalidAnswerError
from portrait.core.models import QuestionType
from portrait.sources.json_source import JsonSource

AUTH = AuthManager()
SESSIONS: dict[str, dict] = {}


def _page(title: str, body: str) -> bytes:
    """Оборачивает HTML-контент в базовый шаблон страницы."""
    doc = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: sans-serif; max-width: 760px; margin: 40px auto; padding: 0 16px; line-height: 1.5; }}
    .card {{ border: 1px solid #ddd; border-radius: 8px; padding: 20px; margin-bottom: 20px; }}
    .err {{ color: #b00020; font-weight: bold; }}
    .ok {{ color: #0b6e4f; font-weight: bold; }}
    input[type=text], input[type=password] {{ padding: 8px; width: 260px; margin: 4px 0 12px; display: block; }}
    button {{ padding: 8px 16px; cursor: pointer; }}
    pre {{ background: #f6f8fa; padding: 14px; border-radius: 6px; white-space: pre-wrap; }}
  </style>
</head>
<body>
  <h1>Портрет личности</h1>
  {body}
</body>
</html>"""
    return doc.encode("utf-8")


class PortraitWebHandler(BaseHTTPRequestHandler):
    """Обработчик HTTP-запросов для ролей Администратора и Пользователя."""

    def _send_html(self, title: str, body: str, status: int = 200) -> None:
        data = _page(title, body)
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_form(self) -> dict[str, list[str]]:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8")
        return urllib.parse.parse_qs(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        sid = params.get("sid", [""])[0]

        if parsed.path == "/":
            self._render_login()
        elif parsed.path == "/admin" and sid in SESSIONS and SESSIONS[sid]["role"] == "admin":
            self._render_admin(sid)
        elif parsed.path == "/select" and sid in SESSIONS and SESSIONS[sid]["role"] == "user":
            self._render_select_methods(sid)
        elif parsed.path == "/survey" and sid in SESSIONS and SESSIONS[sid]["role"] == "user":
            self._render_survey(sid)
        elif parsed.path == "/export_csv" and sid in SESSIONS and SESSIONS[sid]["role"] == "admin":
            csv_path = AUTH.results_dir / "all_results_excel.csv"
            content = csv_path.read_bytes() if csv_path.exists() else "Пока нет данных".encode("utf-8-sig")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="all_results_excel.csv"')
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            self._render_login("Сессия не найдена. Войдите заново.")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        form = self._read_form()
        sid = form.get("sid", [""])[0]

        if parsed.path == "/login":
            role = form.get("role", ["user"])[0]
            login = form.get("login", [""])[0]
            password = form.get("password", [""])[0]
            try:
                acc = AUTH.authenticate(login, password, expected_role=role)
            except AuthError as err:
                self._render_login(str(err))
                return

            new_sid = uuid.uuid4().hex
            SESSIONS[new_sid] = {"login": acc.login, "role": acc.role}
            target = f"/admin?sid={new_sid}" if acc.role == "admin" else f"/select?sid={new_sid}"
            self.send_response(303)
            self.send_header("Location", target)
            self.end_headers()

        elif parsed.path == "/admin_action" and sid in SESSIONS and SESSIONS[sid]["role"] == "admin":
            action = form.get("action", [""])[0]
            admin_login = SESSIONS[sid]["login"]
            try:
                if action == "create_user":
                    AUTH.create_user(form.get("new_login", [""])[0], form.get("new_pass", [""])[0])
                    self._render_admin(sid, message="Новый пользователь успешно создан.")
                elif action == "change_pass":
                    AUTH.change_admin_password(admin_login, form.get("admin_pass", [""])[0])
                    self._render_admin(sid, message="Пароль администратора изменён.")
            except AuthError as err:
                self._render_admin(sid, error=str(err))

        elif parsed.path == "/start_survey" and sid in SESSIONS and SESSIONS[sid]["role"] == "user":
            chosen_ids = form.get("method_id", [])
            if len(chosen_ids) != 2:
                self._render_select_methods(sid, error="Нужно выбрать ровно 2 методики.")
                return
            all_methods = JsonSource().load_methods()
            selected = [m for m in all_methods if m.id in chosen_ids]
            SESSIONS[sid]["survey"] = SurveySession(selected)
            self.send_response(303)
            self.send_header("Location", f"/survey?sid={sid}")
            self.end_headers()

        elif parsed.path == "/answer" and sid in SESSIONS and "survey" in SESSIONS[sid]:
            session: SurveySession = SESSIONS[sid]["survey"]
            question = session.current_question()
            raw_val = form.get("answer", [""])[0].strip()
            try:
                if question.options:
                    val = question.options[int(raw_val) - 1].value
                elif question.type == QuestionType.NUMBER:
                    num = float(raw_val.replace(",", "."))
                    val = int(num) if num.is_integer() else num
                else:
                    val = raw_val
                session.answer(val)
            except (ValueError, IndexError, InvalidAnswerError):
                self._render_survey(sid, error="Некорректный ответ, попробуйте снова.")
                return

            if session.is_finished():
                user_login = SESSIONS[sid]["login"]
                portrait = collect(session.finish(), user_login)
                AUTH.save_user_result(user_login, portrait)
                SESSIONS[sid]["portrait_text"] = to_text(portrait)

            self.send_response(303)
            self.send_header("Location", f"/survey?sid={sid}")
            self.end_headers()

    def _render_login(self, error: str = "") -> None:
        err_html = f'<p class="err">{html.escape(error)}</p>' if error else ""
        body = f"""
        <div class="card">
          <h2>Вход в систему</h2>
          {err_html}
          <form method="post" action="/login">
            <label><input type="radio" name="role" value="user" checked> Войти как Пользователь</label><br>
            <label><input type="radio" name="role" value="admin"> Войти как Администратор</label><br><br>
            <label>Логин: <input type="text" name="login" required></label>
            <label>Пароль: <input type="password" name="password" maxlength="12" required></label>
            <button type="submit">Войти</button>
          </form>
          <p><small>Первый вход администратора: логин <b>admin</b>, пароль <b>admin</b>.</small></p>
        </div>"""
        self._send_html("Вход — Портрет личности", body)

    def _render_admin(self, sid: str, message: str = "", error: str = "") -> None:
        msg_html = f'<p class="ok">{html.escape(message)}</p>' if message else ""
        err_html = f'<p class="err">{html.escape(error)}</p>' if error else ""
        users_list = ", ".join(AUTH.list_users()) or "пока нет"
        body = f"""
        <p><a href="/">← Выйти</a></p>
        {msg_html}{err_html}
        <div class="card">
          <h3>Создать пользователя</h3>
          <form method="post" action="/admin_action">
            <input type="hidden" name="sid" value="{sid}">
            <input type="hidden" name="action" value="create_user">
            <label>Логин пользователя: <input type="text" name="new_login" required></label>
            <label>Пароль (до 12 символов): <input type="text" name="new_pass" maxlength="12" required></label>
            <button type="submit">Создать пользователя</button>
          </form>
          <p>Созданные пользователи: <b>{html.escape(users_list)}</b></p>
        </div>
        <div class="card">
          <h3>Изменить личный пароль администратора</h3>
          <form method="post" action="/admin_action">
            <input type="hidden" name="sid" value="{sid}">
            <input type="hidden" name="action" value="change_pass">
            <label>Новый пароль (до 12 символов): <input type="password" name="admin_pass" maxlength="12" required></label>
            <button type="submit">Сохранить новый пароль</button>
          </form>
        </div>
        <div class="card">
          <h3>Ответы пользователей (Excel)</h3>
          <p><a href="/export_csv?sid={sid}">Скачать таблицу ответов для Excel (.csv)</a></p>
        </div>"""
        self._send_html("Панель администратора", body)

    def _render_select_methods(self, sid: str, error: str = "") -> None:
        err_html = f'<p class="err">{html.escape(error)}</p>' if error else ""
        methods = JsonSource().load_methods()
        items = "\n".join(
            f'<label style="display:block; margin:6px 0;">'
            f'<input type="checkbox" name="method_id" value="{html.escape(m.id)}"> '
            f'{html.escape(m.name)}</label>'
            for m in methods
        )
        body = f"""
        <p><a href="/">← Выйти</a></p>
        <div class="card">
          <h2>Выберите ровно 2 методики для прохождения</h2>
          {err_html}
          <form method="post" action="/start_survey">
            <input type="hidden" name="sid" value="{sid}">
            {items}
            <br>
            <button type="submit">Начать опрос</button>
          </form>
        </div>"""
        self._send_html("Выбор методик", body)

    def _render_survey(self, sid: str, error: str = "") -> None:
        data = SESSIONS[sid]
        if "portrait_text" in data:
            body = f"""
            <div class="card">
              <p class="ok">Опрос завершён! Ваши ответы сохранены.</p>
              <details>
                <summary style="cursor:pointer; font-weight:bold;">Нажмите, чтобы посмотреть свои результаты</summary>
                <pre>{html.escape(data["portrait_text"])}</pre>
              </details>
              <br>
              <a href="/select?sid={sid}">Пройти ещё 2 методики</a> | <a href="/">Выйти</a>
            </div>"""
            self._send_html("Результаты опроса", body)
            return

        session: SurveySession = data["survey"]
        q = session.current_question()
        err_html = f'<p class="err">{html.escape(error)}</p>' if error else ""
        if q.options:
            inputs = "\n".join(
                f'<label style="display:block; margin:6px 0;">'
                f'<input type="radio" name="answer" value="{idx}" required> '
                f'{html.escape(opt.label)}</label>'
                for idx, opt in enumerate(q.options, start=1)
            )
        else:
            inputs = '<input type="text" name="answer" required>'

        body = f"""
        <div class="card">
          <p><small>Вопрос {session.progress().number} из {session.progress().total}</small></p>
          <h3>{html.escape(q.text)}</h3>
          {err_html}
          <form method="post" action="/answer">
            <input type="hidden" name="sid" value="{sid}">
            {inputs}
            <br>
            <button type="submit">Ответить</button>
          </form>
        </div>"""
        self._send_html("Прохождение опроса", body)


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Запускает локальный веб-сервер."""
    server = HTTPServer((host, port), PortraitWebHandler)
    print(f"Сайт запущен: http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    run_server()
