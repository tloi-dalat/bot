import logging

import discord

from bot import config
from bot.client import Bot


def main() -> None:
    settings = config.load()
    discord.utils.setup_logging(level=getattr(logging, settings.log_level.upper(), logging.INFO), root=True)
    logging.getLogger('discord.gateway').setLevel(logging.WARNING)
    logging.getLogger('httpx').setLevel(logging.WARNING)
    Bot(settings).run(settings.discord_token, log_handler=None)


if __name__ == '__main__':
    main()
