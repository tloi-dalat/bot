from dataclasses import dataclass

import discord


@dataclass(frozen=True)
class Policy:
    channel_ids: frozenset[int] = frozenset()
    role_ids: frozenset[int] = frozenset()
    user_ids: frozenset[int] = frozenset()

    def allows_channel(self, channel: discord.abc.Messageable) -> bool:
        channel_id = getattr(channel, 'id', None)
        parent_id = getattr(channel, 'parent_id', None)
        return channel_id in self.channel_ids or parent_id in self.channel_ids

    def allows_author(self, author: discord.abc.User) -> bool:
        if author.id in self.user_ids:
            return True
        roles = getattr(author, 'roles', ())
        return any(role.id in self.role_ids for role in roles)

    def allows(self, message: discord.Message) -> bool:
        if message.guild is None:
            return False
        return self.allows_channel(message.channel) and self.allows_author(message.author)
