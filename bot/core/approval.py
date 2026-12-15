import asyncio
import logging

import discord

from bot.core.access import Policy

log = logging.getLogger(__name__)


class ApprovalView(discord.ui.View):
    def __init__(self, policy: Policy, timeout: float) -> None:
        super().__init__(timeout=timeout)
        self.policy = policy
        self.decision: asyncio.Future[tuple[bool, str]] = asyncio.get_running_loop().create_future()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.policy.allows_author(interaction.user):
            return True
        await interaction.response.send_message('Only on-call responders can approve this.', ephemeral=True)
        return False

    async def _decide(self, interaction: discord.Interaction, approved: bool) -> None:
        if self.decision.done():
            await interaction.response.defer()
            return
        self.decision.set_result((approved, interaction.user.display_name))
        for item in self.children:
            item.disabled = True
        verdict = f'✅ approved by {interaction.user.display_name}' if approved else (
            f'❌ denied by {interaction.user.display_name}')
        content = (interaction.message.content if interaction.message else '') + f'\n-# {verdict}'
        await interaction.response.edit_message(content=content, view=self)
        self.stop()

    @discord.ui.button(label='Run', style=discord.ButtonStyle.success)
    async def run(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._decide(interaction, True)

    @discord.ui.button(label='Deny', style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._decide(interaction, False)

    async def on_timeout(self) -> None:
        if not self.decision.done():
            self.decision.set_result((False, ''))


async def ask(
    destination: discord.abc.Messageable, policy: Policy, text: str, timeout: float = 120,
) -> tuple[bool, str]:
    view = ApprovalView(policy, timeout)
    message = await destination.send(
        f'🔐 {text}', view=view, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True,
    )
    approved, who = await view.decision
    if not who:
        for item in view.children:
            item.disabled = True
        try:
            await message.edit(content=f'{message.content}\n-# ⌛ not approved within {timeout:.0f}s', view=view)
        except discord.HTTPException:
            log.warning('could not mark the approval as expired', exc_info=True)
    return approved, who


async def ask_on(
    message: discord.Message, restore: str, policy: Policy, text: str, timeout: float = 120,
) -> tuple[bool, str]:
    view = ApprovalView(policy, timeout)
    try:
        await message.edit(
            content=f'🔐 {text}', view=view, allowed_mentions=discord.AllowedMentions.none(), suppress=True,
        )
        return await view.decision
    finally:
        view.stop()
        try:
            await message.edit(content=restore, view=None)
        except discord.HTTPException:
            log.warning('could not restore the message after an approval', exc_info=True)
