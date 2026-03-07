import os
import telebot
from flask import Flask, request
import requests
import time

# ========== ПОЛУЧЕНИЕ ТОКЕНОВ ИЗ ПЕРЕМЕННЫХ ОКРУЖЕНИЯ ==========
TELEGRAM_TOKEN = os.environ.get('8337211344:AAEXlwNP5LbFsqv-oq7DL3N0djP7a5rweGM')
OPENROUTER_API_KEY = os.environ.get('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')

# Проверка наличия токенов
if not TELEGRAM_TOKEN:
    print("❌ ОШИБКА: TELEGRAM_TOKEN не найден!")
    exit(1)

if not OPENROUTER_API_KEY:
    print("⚠️ ВНИМАНИЕ: OPENROUTER_API_KEY не найден. Бот будет работать без нейросети.")
# =============================================================

# Создаем бота и Flask приложение
bot = telebot.TeleBot(TELEGRAM_TOKEN)
app = Flask(__name__)

# ========== ФУНКЦИЯ ДЛЯ ЗАПРОСА К НЕЙРОСЕТИ ==========
def ask_neural_network(user_message):
    """Отправляет запрос к OpenRouter и возвращает ответ нейросети"""
    
    if not OPENROUTER_API_KEY:
        return None
    
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json"
    }
    
    data = {
        "model": "openrouter/free",
        "messages": [
            {"role": "system", "content": "Ты полезный ассистент. Отвечай кратко и по делу."},
            {"role": "user", "content": user_message}
        ],
        "max_tokens": 500,
        "temperature": 0.7
    }
    
    try:
        response = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers=headers,
            json=data,
            timeout=15
        )
        
        if response.status_code == 200:
            result = response.json()
            return result['choices'][0]['message']['content']
        else:
            print(f"Ошибка API: {response.status_code}")
            return None
    except Exception as e:
        print(f"Ошибка при запросе: {e}")
        return None

# ========== ОБРАБОТЧИКИ КОМАНД ==========

# Команда /start
@bot.message_handler(commands=['start'])
def start_command(message):
    welcome_text = (
        "👋 Привет! Я бот на базе нейросети!\n\n"
        "📝 Просто напиши мне любое сообщение, и я отвечу.\n"
        "🤖 Использую OpenRouter для генерации ответов."
    )
    bot.reply_to(message, welcome_text)

# Команда /help
@bot.message_handler(commands=['help'])
def help_command(message):
    help_text = (
        "📋 Доступные команды:\n"
        "/start - начать работу\n"
        "/help - показать это сообщение\n"
        "/status - проверить состояние бота\n\n"
        "Или просто напиши любой текст - я отвечу!"
    )
    bot.reply_to(message, help_text)

# Команда /status
@bot.message_handler(commands=['status'])
def status_command(message):
    status = "✅ Бот работает нормально"
    if OPENROUTER_API_KEY:
        status += "\n✅ Нейросеть подключена"
    else:
        status += "\n❌ Нейросеть не подключена (нет ключа)"
    bot.reply_to(message, status)

# Обработка всех текстовых сообщений
@bot.message_handler(func=lambda message: True)
def handle_message(message):
    user_text = message.text
    user_name = message.from_user.first_name
    
    print(f"📨 Сообщение от {user_name}: {user_text[:50]}...")
    
    # Показываем что бот печатает
    bot.send_chat_action(message.chat.id, 'typing')
    
    # Пытаемся получить ответ от нейросети
    neural_response = ask_neural_network(user_text)
    
    if neural_response:
        # Если нейросеть ответила - отправляем её ответ
        bot.reply_to(message, neural_response)
    else:
        # Если нейросеть не ответила - отправляем простое эхо
        bot.reply_to(message, f"Ты написал: {user_text}")

# ========== ВЕБХУК ДЛЯ RENDER ==========
@app.route('/webhook', methods=['POST'])
def webhook():
    """Принимает обновления от Telegram"""
    update = telebot.types.Update.de_json(request.stream.read().decode('utf-8'))
    bot.process_new_updates([update])
    return 'OK', 200

@app.route('/')
def home():
    """Главная страница для проверки"""
    return "✅ Telegram Bot is running on Render!"

# ========== ЗАПУСК БОТА ==========
if __name__ == "__main__":
    print("🚀 Запуск бота...")
    
    # Получаем порт из переменных окружения Render
    port = int(os.environ.get('PORT', 5000))
    
    # Получаем имя хоста для вебхука
    render_hostname = os.environ.get('RENDER_EXTERNAL_HOSTNAME')
    
    if render_hostname:
        # Устанавливаем вебхук
        webhook_url = f"https://{render_hostname}/webhook"
        bot.remove_webhook()
        time.sleep(1)
        bot.set_webhook(url=webhook_url)
        print(f"✅ Вебхук установлен: {webhook_url}")
    else:
        print("⚠️ RENDER_EXTERNAL_HOSTNAME не найден, вебхук не установлен")
    
    print(f"✅ Бот запущен на порту {port}")
    
    # Запускаем Flask сервер
    app.run(host='0.0.0.0', port=port)
