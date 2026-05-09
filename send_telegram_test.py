from utils.config import load_settings
from utils.telegram import TelegramNotifier


def main() -> None:
    settings = load_settings()
    notifier = TelegramNotifier(
        enabled=settings.telegram_alerts_enabled,
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        timeout_seconds=settings.telegram_timeout_seconds,
    )

    if not notifier.is_configured():
        print(
            "Telegram is not configured. Set TELEGRAM_ALERTS_ENABLED=true, "
            "TELEGRAM_BOT_TOKEN, and TELEGRAM_CHAT_ID in .env."
        )
        return

    sent = notifier.send_text(
        "EV Bot Telegram test: signal-only notifications are configured."
    )
    if sent:
        print("Telegram test message sent.")


if __name__ == "__main__":
    main()
