# Futures Bot

Инструкция запуска Telegram-бота на Windows.

## 1. Подготовить окружение

Открой PowerShell и перейди в папку проекта:

\`\`\`powershell
cd E:\26vustrel\futures-bot
\`\`\`

Если виртуальное окружение ещё не создано:

\`\`\`powershell
py -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
\`\`\`

## 2. Заполнить настройки

Создай файл \`.env\` на основе \`.env.example\`:

\`\`\`powershell
Copy-Item .env.example .env
\`\`\`

Укажи в \`.env\`:

\`\`\`env
TELEGRAM_BOT_TOKEN=токен_от_BotFather
TELEGRAM_CHAT_ID=твой_chat_id
\`\`\`

Если Telegram недоступен напрямую, добавь HTTP или SOCKS5-прокси:

\`\`\`env
TELEGRAM_PROXY=socks5://127.0.0.1:1080
\`\`\`

Важно: TgWsProxy на MTProto-порту 1443 не является SOCKS5/HTTP-прокси для Telegram Bot API. Нужен прокси, который явно предоставляет SOCKS5 или HTTP-порт.

## 3. Запуск вручную

Запуск через скрипт из папки проекта (например, \`E:\26vustrel\futures-bot\`):

\`\`\`powershell
.\run_bot.bat
\`\`\`

Скрипт сам переключится в папку проекта, при необходимости создаст виртуальное
окружение и установит зависимости. Если \`.env\` отсутствует, он создаст его
из \`.env.example\` и откроет для настройки токена.

Либо запусти вручную:

\`\`\`powershell
.\venv\Scripts\python.exe main.py
\`\`\`

Окно PowerShell не закрывай. Бот собирает данные и принимает команды, пока процесс запущен.

Проверь работу в Telegram:

\`\`\`text
/start
GO!!
/status
/coins
/paper
/backtest
\`\`\`

Кнопка \`GO!!\` обновляет публичные рыночные данные и показывает лучший
доступный кандидат, даже если его импульс слабый или интервалы расходятся.
В этом случае бот помечает идею как слабую. При наличии CoinGecko-логотипа
он отправляется вместе с отчётом. Это аналитическая оценка, не гарантия
прибыли; реальные ордера бот не открывает.

Для остановки нажми \`Ctrl+C\`.

## 4. Автозапуск Windows

Установи автозапуск один раз:

\`\`\`powershell
powershell -ExecutionPolicy Bypass -File .\tools\install_autostart.ps1
\`\`\`

После установки останови ручной запуск через \`Ctrl+C\`, затем запусти задачу:

\`\`\`powershell
Start-ScheduledTask -TaskName FuturesBot
\`\`\`

Не запускай ручной процесс и Scheduled Task одновременно: Telegram может выдать ошибку двойного polling.

Удаление автозапуска:

\`\`\`powershell
powershell -ExecutionPolicy Bypass -File .\tools\uninstall_autostart.ps1
\`\`\`

## 5. Просмотр логов

Лог автозапуска:

\`\`\`powershell
Get-Content .\logs\autostart.log -Tail 50 -Wait
\`\`\`

Лог бота:

\`\`\`powershell
Get-Content .\logs\futures-bot.log -Tail 50 -Wait
\`\`\`

## 6. Условия постоянной работы

Компьютер должен быть:

- включён;
- подключён к интернету;
- не переведён в спящий режим;
- с запущенной задачей \`FuturesBot\`.

Закрытие окна PowerShell при ручном запуске останавливает бота. При использовании Scheduled Task закрытие окна не влияет на работу процесса.

