## IMPORTS ##
from discord.ext import commands
import discord

from pathlib import Path
import json
import sys

intents = discord.Intents.all()
discord_client = commands.Bot(command_prefix = '*', intents = intents, status = discord.Status.online)

@discord_client.event
async def on_ready():
    await discord_client.sync_commands()
    print("### Discord Client Ready ###")

if __name__ == "__main__":
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError(
            "This project currently only supports Python 3.11.x."
    )
    
    data = Path("data")
    data.mkdir(exist_ok=True)

    config_path = Path("data/config.json")

    if not config_path.exists():

        print("config.json is not present, creating new file\n")

        print("1. Go to https://discord.com/developers/applications/")
        print("2. Create a new application and give it a name")
        print("3. Click on the Bot tab, click Reset Token, and copy the new token it gives you")
        discord_token = input("4. Paste the token here: ")

        new_config = {
            "discord" :
            {
                "token": discord_token
            }
        }

        with config_path.open("w") as file:
            json.dump(new_config, file, indent=4)

    with config_path.open("r") as file:
        config_data = json.load(file)

    from stream_scheduler import StreamScheduler
    discord_client.add_cog(StreamScheduler(discord_client))

    try:
        discord_client.run(config_data["discord"]["token"])
    except Exception as e:
        print(f"Error logging into discord client. Was the token entered correctly. E000\n{e}")
        sys.exit(1)