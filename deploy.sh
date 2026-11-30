#!/usr/bin/env bash
# ============================================================
# Деплой Futures Bot на Oracle Cloud (Ubuntu) одной командой.
#
#   bash deploy.sh
#
# Что делает:
#   1. Устанавливает Docker (если нет)
#   2. Проверяет .env (токен/чат) — без них бот не запустится
#   3. Собирает и поднимает контейнер, с авто-рестартом
#   4. Печатает статус и логи
#
# Запускать из папки проекта (там, где Dockerfile и docker-compose.yml).
# ============================================================
set -euo pipefail

echo "==> [1/5] Проверяем .env (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) ..."
if [ ! -f .env ]; then
    echo "ОШИБКА: файл .env не найден. Создай его, например:"
    echo '  echo "TELEGRAM_BOT_TOKEN=твой_токен" > .env'
    echo '  echo "TELEGRAM_CHAT_ID=твой_id" >> .env'
    exit 1
fi
# .env подставляется docker compose'ом — здесь только предупреждение о пустоте
grep -q "TELEGRAM_BOT_TOKEN=.\+" .env || { echo "ПРЕДУПРЕЖДЕНИЕ: TELEGRAM_BOT_TOKEN пуст или не задан."; }
grep -q "TELEGRAM_CHAT_ID=.\+" .env  || { echo "ПРЕДУПРЕЖДЕНИЕ: TELEGRAM_CHAT_ID пуст или не задан."; }

echo "==> [2/5] Устанавливаем Docker ..."
if command -v docker >/dev/null 2>&1; then
    echo "Docker уже установлен: $(docker --version)"
else
    sudo apt-get update -qq
    sudo apt-get install -y -qq \
        ca-certificates curl gnupg docker.io docker-compose-v2
    sudo systemctl enable --now docker
    echo "Docker установлен."
fi

# чтобы пользователь ubuntu мог дергать docker без sudo (применится после релогина)
if ! groups | grep -q docker; then
    sudo usermod -aG docker "$USER"
    echo "Пользователь добавлен в группу docker — перезайди по ssh (exit, затем ssh заново),"
    echo "если следующая команда выдаст permission denied."
fi

echo "==> [3/5] Проверяем ключевые файлы проекта ..."
for f in Dockerfile docker-compose.yml requirements.txt main.py; do
    [ -f "$f" ] || { echo "ОШИБКА: не найден файл $f — запускай из папки проекта."; exit 1; }
done

echo "==> [4/5] Собираем и запускаем бота ..."
sudo docker compose up -d --build

echo "==> [5/5] Статус и логи ..."
sleep 3
sudo docker compose ps
echo "----- последние строки лога (Ctrl+C не отключает бота) -----"
sudo docker compose logs --tail=20 bot || true

echo ""
echo "Готово! Бот запущен в контейнере и сам перезапускается после перезагрузки."
echo "Команды:"
echo "  sudo docker compose logs -f bot   # смотреть логи live"
echo "  sudo docker compose restart bot   # перезапустить"
echo "  sudo docker compose down          # остановить"