from __future__ import annotations
import paramiko
import asyncio
import io
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from html import escape
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.error import NetworkError, TimedOut
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, ConversationHandler, MessageHandler, filters

WAIT_EMAIL, WAIT_EMAIL_CONFIRM, WAIT_PHONE, WAIT_PHONE_CONFIRM, WAIT_PASSWORD = range(5)
YES = "Да"
NO = "Нет"


@dataclass
class Settings:
    token: str
    db_user: str
    db_password: str
    db_host: str
    db_port: int
    db_name: str
    repl_user: str
    repl_password: str
    repl_host: str
    repl_port: int
    repl_name: str


def load_settings() -> Settings:
    load_dotenv()
    get = lambda name, default="": os.getenv(name, default).strip()
    settings = Settings(
        token=get("TOKEN"),
        db_user=get("DB_USER"),
        db_password=get("DB_PASSWORD"),
        db_host=get("DB_HOST"),
        db_port=int(get("DB_PORT", "5432")),
        db_name=get("DB_DATABASE"),
        repl_user=get("DB_REPL_USER"),
        repl_password=get("DB_REPL_PASSWORD"),
        repl_host=get("DB_REPL_HOST"),
        repl_port=int(get("DB_REPL_PORT", "5432")),
        repl_name=get("DB_REPL_DATABASE"),
    )
    if not all([settings.token, settings.db_user, settings.db_password, settings.db_host, settings.db_name,
                settings.repl_user, settings.repl_password, settings.repl_host, settings.repl_name]):
        raise RuntimeError("Заполните обязательные параметры в .env")
    return settings


S = load_settings()
Path("logs").mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.FileHandler("logs/bot.log", encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("devops_bot")


def menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [["Найти email", "Найти телефон"], ["Проверить пароль", "Email из БД"],
         ["Телефоны из БД", "Проверить БД"], ["Логи репликации"]],
        resize_keyboard=True,
    )


def confirm_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[YES, NO]], resize_keyboard=True, one_time_keyboard=True)


async def reply(update: Update, text: str, **kwargs) -> None:
    for attempt in range(3):
        try:
            await update.effective_message.reply_text(text, **kwargs)
            return
        except (TimedOut, NetworkError):
            if attempt == 2:
                raise
            await asyncio.sleep(2)


async def send_output(update: Update, title: str, output: str) -> None:
    output = output.strip() or "Результат пустой."
    if len(output) > 3500:
        data = io.BytesIO(output.encode("utf-8"))
        data.name = f"{title.replace(' ', '_').lower()}.txt"
        await update.effective_message.reply_document(data, filename=data.name)
        return
    await reply(update, f"{title}\n\n<pre>{escape(output)}</pre>", parse_mode="HTML")


def master_conn():
    return psycopg2.connect(host=S.db_host, port=S.db_port, user=S.db_user, password=S.db_password,
                            dbname=S.db_name, connect_timeout=10)


def repl_conn():
    return psycopg2.connect(host=S.repl_host, port=S.repl_port, user=S.repl_user, password=S.repl_password,
                            dbname=S.repl_name, connect_timeout=10)


def insert_values(table: str, column: str, values: list[str]) -> int:
    added = 0
    with master_conn() as conn, conn.cursor() as cur:
        for value in values:
            cur.execute(f"INSERT INTO {table} ({column}) VALUES (%s) ON CONFLICT ({column}) DO NOTHING", (value,))
            added += cur.rowcount
    return added


def select_values(table: str, column: str) -> list[tuple[int, str]]:
    with repl_conn() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT id, {column} FROM {table} ORDER BY id LIMIT 100")
        return cur.fetchall()


def emails(text: str) -> list[str]:
    return sorted(set(re.findall(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", text)))


def phones(text: str) -> list[str]:
    pattern = r"(?<!\d)(?:\+7|8)[\s-]?\(?\d{3}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)"
    return sorted(set(item.strip() for item in re.findall(pattern, text)))


def password_errors(value: str) -> list[str]:
    errors = []
    if len(value) < 8: errors.append("минимальная длина 8 символов")
    if not re.search(r"[A-ZА-Я]", value): errors.append("нет заглавной буквы")
    if not re.search(r"[a-zа-я]", value): errors.append("нет строчной буквы")
    if not re.search(r"\d", value): errors.append("нет цифры")
    if not re.search(r"[!@#$%^&*()]", value): errors.append("нет специального символа !@#$%^&*()")
    return errors


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, "Бот запущен. Выберите действие.", reply_markup=menu())


async def find_email_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "Отправьте текст для поиска email.", reply_markup=ReplyKeyboardRemove())
    return WAIT_EMAIL


async def find_email_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    found = emails(update.effective_message.text or "")
    if not found:
        await reply(update, "Email-адреса не найдены.", reply_markup=menu())
        return ConversationHandler.END
    context.user_data["emails"] = found
    await reply(update, "Найденные email:\n\n" + "\n".join(found) + "\n\nЗаписать в БД?", reply_markup=confirm_menu())
    return WAIT_EMAIL_CONFIRM


async def confirm_email(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    answer = (update.effective_message.text or "").strip().lower()
    if answer == NO.lower():
        await reply(update, "Запись отменена.", reply_markup=menu())
        return ConversationHandler.END
    if answer != YES.lower():
        await reply(update, "Выберите Да или Нет.", reply_markup=confirm_menu())
        return WAIT_EMAIL_CONFIRM
    try:
        added = insert_values("emails", "email", context.user_data.get("emails", []))
        await reply(update, f"Запись выполнена. Добавлено: {added}.", reply_markup=menu())
    except Exception as exc:
        log.exception("Email insert failed")
        await reply(update, f"Ошибка записи: {exc}", reply_markup=menu())
    return ConversationHandler.END


async def find_phone_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "Отправьте текст для поиска телефонов.", reply_markup=ReplyKeyboardRemove())
    return WAIT_PHONE


async def find_phone_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    found = phones(update.effective_message.text or "")
    if not found:
        await reply(update, "Номера телефонов не найдены.", reply_markup=menu())
        return ConversationHandler.END
    context.user_data["phones"] = found
    await reply(update, "Найденные номера:\n\n" + "\n".join(found) + "\n\nЗаписать в БД?", reply_markup=confirm_menu())
    return WAIT_PHONE_CONFIRM


async def confirm_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    answer = (update.effective_message.text or "").strip().lower()
    if answer == NO.lower():
        await reply(update, "Запись отменена.", reply_markup=menu())
        return ConversationHandler.END
    if answer != YES.lower():
        await reply(update, "Выберите Да или Нет.", reply_markup=confirm_menu())
        return WAIT_PHONE_CONFIRM
    try:
        added = insert_values("phone_numbers", "phone_number", context.user_data.get("phones", []))
        await reply(update, f"Запись выполнена. Добавлено: {added}.", reply_markup=menu())
    except Exception as exc:
        log.exception("Phone insert failed")
        await reply(update, f"Ошибка записи: {exc}", reply_markup=menu())
    return ConversationHandler.END


async def password_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "Отправьте пароль для проверки.", reply_markup=ReplyKeyboardRemove())
    return WAIT_PASSWORD


async def password_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    issues = password_errors(update.effective_message.text or "")
    text = "Пароль соответствует требованиям." if not issues else "Пароль не соответствует требованиям:\n- " + "\n- ".join(issues)
    await reply(update, text, reply_markup=menu())
    return ConversationHandler.END


async def get_emails(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        rows = select_values("emails", "email")
        await send_output(update, "Email из БД", "\n".join(f"{i}. {v}" for i, v in rows) or "Таблица пуста.")
    except Exception as exc:
        await reply(update, f"Ошибка чтения: {exc}")


async def get_phones(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        rows = select_values("phone_numbers", "phone_number")
        await send_output(update, "Телефоны из БД", "\n".join(f"{i}. {v}" for i, v in rows) or "Таблица пуста.")
    except Exception as exc:
        await reply(update, f"Ошибка чтения: {exc}")


async def check_db(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        with master_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_is_in_recovery()")
            primary = cur.fetchone()[0]
        with repl_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_is_in_recovery()")
            replica = cur.fetchone()[0]
        await send_output(update, "Проверка PostgreSQL", f"Master pg_is_in_recovery = {primary}\nReplica pg_is_in_recovery = {replica}")
    except Exception as exc:
        await reply(update, f"Ошибка проверки БД: {exc}")



MONITOR_COMMANDS = {
    "get_release": ("Информация о системе", "cat /etc/os-release"),
    "get_uname": ("Версия ядра", "uname -a"),
    "get_uptime": ("Время работы", "uptime"),
    "get_df": ("Дисковое пространство", "df -hT"),
    "get_free": ("Использование памяти", "free -h"),
    "get_mpstat": ("Загрузка CPU", "mpstat 1 1 2>/dev/null || echo 'mpstat не установлен.'"),
    "get_w": ("Активные пользователи", "w"),
    "get_auths": ("События аутентификации", "sudo -n grep -hEi 'Accepted|Failed password|session opened|session closed' /var/log/auth.log 2>/dev/null | tail -n 50 || true"),
    "get_critical": ("Критические события", "sudo -n journalctl -p 0..3 -n 50 --no-pager 2>/dev/null || true"),
    "get_ps": ("Процессы", "ps aux --sort=-%mem | head -n 20"),
    "get_ss": ("Сетевые сокеты", "ss -tulpen 2>/dev/null || ss -tulpn"),
    "get_apt_list": ("Доступные обновления", "apt list --upgradable 2>/dev/null"),
    "get_services": ("Запущенные сервисы", "systemctl list-units --type=service --state=running --no-pager"),
}


def remote_ssh_command(command: str) -> str:
    host = os.getenv("RM_HOST", "").strip()
    port = os.getenv("RM_PORT", "22").strip()
    user = os.getenv("RM_USER", "").strip()
    password = os.getenv("RM_PASSWORD", "")

    if not host or not user or not password:
        raise RuntimeError("Не заполнены RM_HOST, RM_USER или RM_PASSWORD.")

    env = os.environ.copy()
    env["SSHPASS"] = password

    result = subprocess.run(
        [
            "/usr/bin/sshpass", "-e", "ssh",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "PreferredAuthentications=password",
            "-o", "PubkeyAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no",
            "-p", port,
            f"{user}@{host}",
            command,
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=40,
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"SSH завершился с кодом {result.returncode}.")

    return result.stdout.strip()


async def monitor_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command_name = (update.effective_message.text or "").split()[0].lstrip("/").split("@")[0]
    item = MONITOR_COMMANDS.get(command_name)

    if not item:
        return

    title, command = item

    try:
        loop = asyncio.get_running_loop()
        output = await loop.run_in_executor(None, remote_ssh_command, command)
        await send_output(update, title, output or "Команда не вернула вывода.")
    except Exception as exc:
        await reply(update, f"Ошибка выполнения команды: {exc}")


async def repl_logs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    def read_remote_logs() -> str:
        host = os.getenv("RM_HOST", "").strip()
        port = os.getenv("RM_PORT", "22").strip()
        user = os.getenv("RM_USER", "").strip()
        password = os.getenv("RM_PASSWORD", "")

        if not host or not user or not password:
            raise RuntimeError("Не заполнены RM_HOST, RM_USER или RM_PASSWORD.")

        remote_command = (
            "sudo grep -iE 'replication|wal|standby|streaming|primary|recovery|репликации' "
            "/var/log/postgresql/postgresql-15-main.log 2>/dev/null | tail -n 80"
        )

        env = os.environ.copy()
        env["SSHPASS"] = password

        result = subprocess.run(
            [
                "/usr/bin/sshpass", "-e", "ssh",
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", "GlobalKnownHostsFile=/dev/null",
                "-o", "PreferredAuthentications=password",
                "-o", "PubkeyAuthentication=no",
                "-o", "KbdInteractiveAuthentication=no",
                "-p", port,
                f"{user}@{host}",
                remote_command,
            ],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )

        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or f"SSH завершился с кодом {result.returncode}.")

        return result.stdout.strip()

    try:
        loop = asyncio.get_running_loop()
        output = await loop.run_in_executor(None, read_remote_logs)
        await send_output(update, "Логи репликации", output or "Подходящие строки не найдены.")
    except Exception as exc:
        await reply(update, f"Ошибка получения логов репликации: {exc}")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "Действие отменено.", reply_markup=menu())
    return ConversationHandler.END


def app():
    application = ApplicationBuilder().token(S.token).connect_timeout(30).read_timeout(30).write_timeout(30).pool_timeout(30).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("get_emails", get_emails))
    application.add_handler(CommandHandler("get_phone_numbers", get_phones))
    application.add_handler(CommandHandler("check_db", check_db))
    application.add_handler(CommandHandler("get_repl_logs", repl_logs))
    application.add_handler(CommandHandler(
        ["get_release", "get_uname", "get_uptime", "get_df", "get_free",
         "get_mpstat", "get_w", "get_auths", "get_critical", "get_ps",
         "get_ss", "get_apt_list", "get_services"],
        monitor_command,
    ))

    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler("find_email", find_email_start), MessageHandler(filters.Regex("^Найти email$"), find_email_start)],
        states={WAIT_EMAIL: [MessageHandler(filters.TEXT & ~filters.COMMAND, find_email_text)], WAIT_EMAIL_CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, confirm_email)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler("find_phone_number", find_phone_start), MessageHandler(filters.Regex("^Найти телефон$"), find_phone_start)],
        states={WAIT_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, find_phone_text)], WAIT_PHONE_CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, confirm_phone)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler("verify_password", password_start), MessageHandler(filters.Regex("^Проверить пароль$"), password_start)],
        states={WAIT_PASSWORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, password_check)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    application.add_handler(MessageHandler(filters.Regex("^Email из БД$"), get_emails))
    application.add_handler(MessageHandler(filters.Regex("^Телефоны из БД$"), get_phones))
    application.add_handler(MessageHandler(filters.Regex("^Проверить БД$"), check_db))
    application.add_handler(MessageHandler(filters.Regex("^Логи репликации$"), repl_logs))
    return application


if __name__ == "__main__":
    log.info("Bot is starting")
    app().run_polling(timeout=30, drop_pending_updates=True)
