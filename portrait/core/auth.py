"""Управление ролями (администратор и пользователь) и авторизацией.

Модуль использует только стандартную библиотеку Python 3.11+ и обеспечивает
единую логику входа и хранения данных для консольной программы и веб-сайта.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path

from portrait.core.models import Portrait, Status

MAX_PASSWORD_LENGTH = 12
DEFAULT_ADMIN_LOGIN = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"


class AuthError(Exception):
    """Ошибка авторизации или управления учётными записями."""


@dataclass
class UserAccount:
    """Учётная запись в системе."""

    login: str
    password_hash: str
    role: str  # "admin" или "user"


def hash_password(password: str) -> str:
    """Возвращает SHA-256 хеш пароля."""
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def validate_password(password: str) -> None:
    """Проверяет, что пароль не пустой и содержит не более 12 символов."""
    if not password:
        raise AuthError("Пароль не может быть пустым.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AuthError(f"Пароль должен содержать не более {MAX_PASSWORD_LENGTH} символов.")


class AuthManager:
    """Менеджер пользователей, ролей и сохранения результатов."""

    def __init__(self, users_path: str | Path = "data/users.json",
                 results_dir: str | Path = "results") -> None:
        """Инициализирует хранилище пользователей и создаёт админа по умолчанию."""
        self.users_path = Path(users_path)
        self.results_dir = Path(results_dir)
        self._users: dict[str, UserAccount] = {}
        self._load()

    def _load(self) -> None:
        """Загружает пользователей из JSON или создаёт стандартного администратора."""
        if self.users_path.exists():
            raw_data = json.loads(self.users_path.read_text(encoding="utf-8"))
            for item in raw_data.get("users", []):
                account = UserAccount(
                    login=item["login"],
                    password_hash=item["password_hash"],
                    role=item["role"],
                )
                self._users[account.login] = account

        if DEFAULT_ADMIN_LOGIN not in self._users:
            self._users[DEFAULT_ADMIN_LOGIN] = UserAccount(
                login=DEFAULT_ADMIN_LOGIN,
                password_hash=hash_password(DEFAULT_ADMIN_PASSWORD),
                role="admin",
            )
            self._save()

    def _save(self) -> None:
        """Сохраняет список пользователей в JSON-файл."""
        self.users_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "users": [
                {
                    "login": acc.login,
                    "password_hash": acc.password_hash,
                    "role": acc.role,
                }
                for acc in self._users.values()
            ]
        }
        self.users_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def authenticate(self, login: str, password: str, expected_role: str | None = None) -> UserAccount:
        """Проверяет логин, пароль и (опционально) выбранную роль при входе."""
        clean_login = login.strip()
        account = self._users.get(clean_login)
        if account is None or account.password_hash != hash_password(password):
            raise AuthError("Неверный логин или пароль.")
        if expected_role is not None and account.role != expected_role:
            role_name = "администратора" if expected_role == "admin" else "пользователя"
            raise AuthError(f"Эта учётная запись не имеет прав {role_name}.")
        return account

    def change_admin_password(self, admin_login: str, new_password: str) -> None:
        """Меняет личный пароль администратора (не более 12 символов)."""
        account = self._users.get(admin_login)
        if account is None or account.role != "admin":
            raise AuthError("Учётная запись администратора не найдена.")
        validate_password(new_password)
        account.password_hash = hash_password(new_password)
        self._save()

    def create_user(self, login: str, password: str) -> UserAccount:
        """Создаёт нового обычного пользователя (вызывается администратором)."""
        clean_login = login.strip()
        if not clean_login:
            raise AuthError("Логин не может быть пустым.")
        if clean_login in self._users:
            raise AuthError(f"Пользователь с логином «{clean_login}» уже существует.")
        validate_password(password)

        account = UserAccount(
            login=clean_login,
            password_hash=hash_password(password),
            role="user",
        )
        self._users[clean_login] = account
        self._save()
        return account

    def list_users(self) -> list[str]:
        """Возвращает список логинов всех созданных пользователей."""
        return [acc.login for acc in self._users.values() if acc.role == "user"]

    def save_user_result(self, user_login: str, portrait: Portrait) -> Path:
        """Сохраняет результат прохождения в JSON и обновляет общую таблицу CSV для Excel."""
        self.results_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_path = self.results_dir / f"{user_login}_{timestamp}.json"
        json_path.write_text(portrait.to_json() + "\n", encoding="utf-8")

        self._append_to_csv_summary(user_login, timestamp, portrait)
        return json_path

    def _append_to_csv_summary(self, user_login: str, timestamp: str, portrait: Portrait) -> None:
        """Добавляет сводную строку ответов в CSV-файл (открывается в Excel)."""
        csv_path = self.results_dir / "all_results_excel.csv"
        file_exists = csv_path.exists()

        passed_methods = [
            res for res in portrait.results
            if res.status != Status.NO_DATA
        ]

        with csv_path.open("a", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file, delimiter=";")
            if not file_exists:
                writer.writerow([
                    "Дата и время",
                    "Логин пользователя",
                    "ID методики",
                    "Название методики",
                    "Статус",
                    "Баллы по шкалам",
                ])

            for res in passed_methods:
                scores_text = ", ".join(
                    f"{s.scale}: {s.raw}" for s in res.scores
                )
                writer.writerow([
                    timestamp,
                    user_login,
                    res.method_id,
                    res.method_name,
                    str(res.status),
                    scores_text or "без шкал",
                ])
