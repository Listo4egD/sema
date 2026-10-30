"""Статический текст справки SEMA.

Единый источник правды: CLI печатает его по `help`, а установка подставляет его
в промпты и скиллы хостов. Справка ориентирована на пользователя: он работает
только через `/sema`, а CLI и Python система запускает сама.
"""
from __future__ import annotations

HELP_TEXT = """SEMA — самообучающаяся мультиагентная система

Всё делается из OpenCode 2 или Claude Code:
  /sema <запрос>

CLI и Python запускаются системой автоматически — вручную их вызывать не нужно.

Примеры
  /sema Добавь API заказов
  /sema continue
  /sema status
  /sema workflow list
  /sema policy add private/
  /sema help

Задачи
  /sema new "<задача>" [--target <путь>]   создать задачу
  /sema list                              все задачи проекта
  /sema status [ид]                       статус задачи или таблица всех задач
  /sema continue [ид]                     что делать дальше
  /sema configure [ид]                    тесты, дизайн, стек, песочница
  /sema plan show|note [ид]               план задачи
  /sema criteria set|show|freeze [ид]     критерии приёмки и их заморозка
  /sema advance [ид] [--to ШАГ]           перейти на следующий шаг
  /sema slice [ид]                        собрать контекст для воркера
  /sema lint | test [ид]                  запустить линтеры / тесты
  /sema retry [ид]                        повторить попытку с патчем из отчёта
  /sema report show|add [ид]              отчёты, находки, аудит
  /sema finish [ид] ok|fail               завершить задачу

Воркфлоу и режим
  /sema workflow list|show|validate       список, показ и проверка воркфлоу
  /sema workflow set --name "<имя>"       создать воркфлоу из описания
  /sema workflow use <имя>                сделать воркфлоу активным
  /sema workflow apply <ид> <воркфлоу>    сменить воркфлоу задачи (--force)
  /sema parallel plan <ид>                план параллелизации
  /sema parallel start <ид> --mode ...    sequential (по умолчанию) или parallel
  /sema parallel status|ready <ид>        состояние и готовые к запуску шаги

Политика исключений
  /sema policy show [--task <ид>]         эффективные исключения
  /sema policy add|remove <путь> [...]    добавить/убрать свои исключения
  /sema policy check <путь> [...]         проверить путь или команду
  /sema policy sync                       переписать правила и хуки хостов

Проект
  /sema init [--exclude <путь>]           анализ проекта, экспертиза, политика
  /sema doctor                            самодиагностика

Знания и агенты
  /sema knowledge merge|check             слияние правил в экспертизу / проверка
  /sema registry list|match|add           профили агентов

Снимки
  /sema snapshot [ид]                     снапшот текущей попытки
  /sema rollback [ид] --to N              откатить файлы к снапшоту
  /sema fork [ид] --at N                  ответвить задачу от попытки

Свободный текст — это новая задача. Если задача одна, её ИД можно не указывать.
"""

# Пояснение для хостов: пользователь не запускает CLI, это делает агент.
OFFLINE_NOTE = """Пользователь работает только через `/sema` или обычным текстом.
CLI (`python .agents/sema/core/cli.py`) — внутренний слой: команды запускаешь ты сам,
пользователю их не показывай и не проси запускать Python. Справку и описание системы
бери из этого документа, не запускай Python ради `help`, `--help` или рассказа о SEMA."""
