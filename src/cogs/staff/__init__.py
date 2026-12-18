from . import partner_invites, staff


async def setup(bot):
    await staff.setup(bot)
    await partner_invites.setup(bot)
