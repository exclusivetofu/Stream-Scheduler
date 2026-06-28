
## IMPORTS ##
from discord.ext import tasks, commands
import discord

from twitchAPI.oauth import UserAuthenticationStorageHelper
from twitchAPI.type import AuthScope
from twitchAPI.twitch import Twitch
from twitchAPI.helper import first

from datetime import datetime, timedelta
from pathlib import Path
import requests
import random
import json
import time
import os

## HELPERS ADN WRAPPERS ##
async def category_search_autocomlete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.search_twitch_categories(ctx)
    return []

async def saved_categories_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.get_discord_category_choices(ctx)
    return []

async def viewer_segment_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.viewer_segment_autocomplete(ctx)
    return []

def check_json(path: Path, default: dict):
    if not path.exists():
        with path.open("w") as file:
            json.dump(default, file, indent=4)

## CONSTANTS ##

AUTH_SCOPE = [AuthScope.CHAT_READ, AuthScope.CHAT_EDIT,
              AuthScope.CHANNEL_EDIT_COMMERCIAL]

class StreamScheduler(commands.Cog):
    def __init__(self, discord_client: discord.Client):
        config = Path("cache")
        config.mkdir(exist_ok=True)
        
        self.discord_client = discord_client
        self.twitch_client = None



    