## IMPORTS ##
from discord.ext import tasks, commands
import discord

from twitchAPI.object.api import ChannelStreamSchedule
from twitchAPI.chat import Chat, EventData, ChatCommand
from twitchAPI.oauth import UserAuthenticationStorageHelper
from twitchAPI.type import AuthScope, ChatEvent
from twitchAPI.twitch import Twitch
from twitchAPI.helper import first

import obsws_python as obs

from datetime import datetime, timedelta
from zoneinfo import available_timezones
from tzlocal import get_localzone
from pathlib import Path
import requests
import random
import asyncio
import json
import time
import sys


## HELPERS AND WRAPPERS ##
async def twitch_category_search_autocomlete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.twitch_category_search_autocomlete(ctx)
    return []


async def saved_categories_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.get_saved_categories(ctx)
    return []


async def get_timezones_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.get_timezones_autocomplete(ctx)
    return []


async def get_segments_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.get_segments_autocomplete(ctx)

    return []


async def get_saved_segments_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.get_saved_segments_autocomplete(ctx)

    return []


async def get_stream_days_autocomplete_wrapper(ctx: discord.AutocompleteContext):
    if ctx.cog:
        return await ctx.cog.get_stream_days_autocomplete(ctx)

    return []


def load_json(file_name: str) -> dict:
    with open(f"data/{file_name}", "r") as file:
        data = json.load(file)
    return data


def save_json(file_name: str, data: dict):
    with open(f"data/{file_name}", "w") as file:
        json.dump(data, file, indent=4)


def ensure_json(file_name: str, default_data: dict = {}):

    path = Path(f"data/{file_name}")

    if not path.exists():
        save_json(file_name, default_data)
    ...


def next_day_timestamp(hour: int, minute: int = 0):
    tomorrow = datetime.now() + timedelta(days=1)

    target = tomorrow.replace(hour=hour, minute=minute, second=0, microsecond=0)

    return int(target.timestamp())


def days_since(time_stamp: int):
    return round((int(time.time()) - time_stamp) / 86400)


def truncate_title(title: str, max_length: int = 50) -> str:
    return title if len(title) <= max_length else title[: max_length - 3] + "..."


## CONSTANTS ##
AUTH_SCOPE = [
    AuthScope.CHAT_READ,
    AuthScope.CHAT_EDIT,
    AuthScope.CHANNEL_EDIT_COMMERCIAL,
    AuthScope.CHANNEL_MANAGE_SCHEDULE,
    AuthScope.CHANNEL_MANAGE_BROADCAST,
]

DEFAULT_SCHEDULER_CONFIG = {
    "scheduler": {
        "stream_segments": 3,
        "default_segment_duration": 120,
        "ad_break_length": 120,
        "game_cooldown_days": 3,
        "send_live_alert": False,
        "mention_role": None,
        "alerts_channel": None,
        "setup_channel": None,
        "default_stream_time_hour": 12,
        "default_stream_time_minute": 30,
        "timezone_of_broadcasts": str(get_localzone()),
        "run_ads": False,
        "auto_schedule_nearest": False,
        "stream_days": {},
        "save_schedules": False,
        "obs_intergration": {"ip_address": None, "port": 4455, "password": None},
        "warning_minutes": 15,
        "segment_ending_warning": True,
        "segment_start_alert": True,
    }
}

VALID_AD_LENGTHS = [0, 30, 60, 90, 120, 150, 180]

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

ADS_SUPPORTED = ["affiliate", "partner"]


class StreamScheduler(commands.Cog):
    def __init__(self, discord_client: discord.Client):
        self.cache_path = Path("cache")
        self.cache_path.mkdir(exist_ok=True)

        data = Path("data")
        data.mkdir(exist_ok=True)

        self.obs_client: obs.ReqClient = None
        self.discord_client = discord_client
        self.twitch_client: Twitch = None
        self.chat_instance = None

        self.is_live = False

        self.segment_started_at = None
        self.warning_sent = False

        self.segment_embed = None

        self.stream_finished = True

        self.stream_end_task = None

        self.started_live_check = False

    def twitch_setup(self):
        print("There is no Twitch data in config file, making new data.\n")
        print("1. Visit dev.twitch.tv and login with your Twitch account")
        print("2. Click Create an Application")
        print(
            "3. Give it a name ( This will not be the name of your application that shows up in chat )"
        )
        print(
            "4. In the OAuth Redirect URLs enter http://localhost:17563 ( Do not click Add )"
        )
        print("5. For Category, choose Chat Bot")
        print("6. For Client Type select Confedential")
        print("7. Click Create and you should be redirected to the Console page")
        print("8. Click Manage on the application that you just created")
        print("9. Copy the Client ID")
        client_id = input("10. Paste the Client ID here: ")
        print(
            "11. Click New Secret ( If you are asked if you are sure you want to do so click OK/YES )"
        )
        print("12. Copy the Client Secret")
        client_secret = input("13. Paste the Client Secret here: ")
        channel_name = input(
            "14. Enter the name of your twitch channel here ( the name that apprears in twitch.tv/yourchannelname ): "
        )

        channel_name = channel_name.lower().replace(" ", "")

        twitch_config = {
            "twitch": {
                "client_id": client_id,
                "client_secret": client_secret,
                "channel_name": channel_name,
                "broadcaster_id": None,
            }
        }

        self.config.update(twitch_config)

        save_json("config.json", self.config)

    async def twitch_login(self):
        try:
            self.twitch_client = await Twitch(
                self.config["twitch"]["client_id"],
                self.config["twitch"]["client_secret"],
            )
            helper = UserAuthenticationStorageHelper(
                self.twitch_client,
                AUTH_SCOPE,
                storage_path="data/twitch_user_token.json",
            )
            await helper.bind()
        except Exception as e:
            print(
                f"Error logging into Twitch client. Were the Client ID and Secret entered correctly. E001\n{e}"
            )
            sys.exit(1)

        self.broadcaster = await first(
            self.twitch_client.get_users(logins=[self.config["twitch"]["channel_name"]])
        )

        self.chat_instance = await Chat(self.twitch_client)

        self.chat_instance.register_event(ChatEvent.READY, self.twitch_ready)

        self.chat_instance.register_command("as", self.advence_schedule)
        self.chat_instance.register_command("csp", self.change_scheduler_position)

        self.chat_instance.start()

    async def get_box_art(self, category_ids: list):
        files = []
        for category in category_ids:
            image_path = self.cache_path / f"{category}.jpg"

            if not image_path.exists():
                game_data = await first(
                    self.twitch_client.get_games(game_ids=[category])
                )
                image_data = requests.get(
                    game_data.box_art_url.replace("{width}", "300").replace(
                        "{height}", "400"
                    )
                ).content
                with open(image_path, "wb") as file:
                    file.write(image_data)

            file = discord.File(image_path)
            files.append(file)

        return files

    def make_config_display_embed(self):
        embed = discord.Embed(title="Scheduler Configuration Display")

        embed.add_field(
            name="Default Stream Time (/set_stream_days default:True hour:x minute:x)",
            value=f'{self.config["scheduler"]["default_stream_time_hour"]:02}:{self.config["scheduler"]["default_stream_time_minute"]:02}',
        )
        embed.add_field(
            name="Stream Segments (/set_stream_segments)",
            value=self.config["scheduler"]["stream_segments"],
        )

        embed.add_field(
            name="Run Ads (/set_run_ads)",
            value=f'{self.config["scheduler"]["run_ads"]}',
        )
        embed.add_field(
            name="Ad Break Length (/set_ad_break_length)",
            value=f'{self.config["scheduler"]["ad_break_length"]} seconds',
        )

        embed.add_field(
            name="Game Cooldown Days (/set_game_cooldown_days)",
            value=self.config["scheduler"]["game_cooldown_days"],
            inline=False,
        )
        embed.add_field(
            name="Timezone of Broadcasts (/set_timezone)",
            value=self.config["scheduler"]["timezone_of_broadcasts"],
        )

        embed.add_field(
            name="Stream Announcment Channel (/set_alerts_channel)",
            value=f'<#{self.config["scheduler"]["alerts_channel"]}>',
            inline=False,
        )
        embed.add_field(
            name="Auto Schedule Next Stream",
            value=self.config["scheduler"]["auto_schedule_nearest"],
        )

        embed.add_field(
            name="OBS Intergration Settings",
            value=self.config["scheduler"]["obs_intergration"]["ip_address"],
        )
        embed.add_field(
            name="OBS Intergration Settings",
            value=self.config["scheduler"]["obs_intergration"]["port"],
        )
        embed.add_field(
            name="OBS Intergration Settings",
            value=self.config["scheduler"]["obs_intergration"]["password"],
        )

        embed.add_field(
            name="Scheduler Channel(/set_bot_channel)",
            value=f'<#{self.config["scheduler"]["setup_channel"]}>',
        )

        embed.add_field(name="Stream Days (/set_stream_days)", value="", inline=False)

        if self.config["scheduler"]["stream_days"]:
            for day_name, data in self.config["scheduler"]["stream_days"].items():
                embed.add_field(
                    name=day_name, value=f'{data["hour"]:02}:{data["minute"]:02}'
                )
        else:
            embed.add_field(name="No days in schedule", value="")

        embed.set_footer(text="View this at anytime with /display_config")

        return embed

    async def send_schedule_alert(self, modified: bool):
        stream_plan = load_json("stream_plan.json")
        saved_categories = load_json("saved_categories.json")

        if modified:
            message = f'@everyone\nThe schedule has been changed\nHere is the new stream plan for <t:{stream_plan["time"]}:F> (in <t:{stream_plan["time"]}:R>):\n\n'
        else:
            message = f'@everyone\nHere is the stream plan for <t:{stream_plan["time"]}:F> (in <t:{stream_plan["time"]}:R>):\n\n'

        segment = 1
        games = []

        while segment <= self.config["scheduler"]["stream_segments"]:
            category_id = stream_plan[f"segment{segment}"]["category"]
            game_name = saved_categories[category_id]["game_name"]
            title = saved_categories[category_id]["last_title_used"]

            games.append(category_id)

            message += f"Segment {segment}: {game_name} \n"
            message += f"Title of stream: {title}\n"

            segment += 1

        files = await self.get_box_art(games)

        channel = self.discord_client.get_channel(
            self.config["scheduler"]["alerts_channel"]
        )
        await channel.send(content=message, files=files)

    def set_segment_timecode(self):
        stream_plan = load_json("stream_plan.json")

        position = stream_plan["schedule_position"]

        status = self.obs_client.get_record_status()

        stream_plan[f"segment{position}"]["start_timecode"] = status.output_duration

        save_json("stream_plan.json", stream_plan)

    async def blastoff(self):
        streamer_name = self.config["twitch"]["channel_name"]
        stream_plan = load_json("stream_plan.json")
        saved_categories = load_json("saved_categories.json")

        channel = self.discord_client.get_channel(
            self.config["scheduler"]["alerts_channel"]
        )

        if self.config["scheduler"]["mention_role"] is None:
            message = "@everyone\n"
        else:
            message = f"<@&{self.config['scheduler']['mention_role']}>\n"

        message += f"{streamer_name} is now live\n\nStarting with {saved_categories[stream_plan['segment1']['category']]['game_name']} - {stream_plan['segment1']['title']}\n\nTune in at https://www.twitch.tv/{streamer_name}"

        await channel.send(message)

    # Scheduler Functions
    def choose_games(self):
        current_time = int(time.time())
        saved_categories = load_json("saved_categories.json")

        eligible = [
            category
            for category in list(saved_categories.keys())
            if days_since(saved_categories[category]["last_played_on_stream"])
            >= self.config["scheduler"]["game_cooldown_days"]
        ]

        games_selection = random.sample(
            eligible, self.config["scheduler"]["stream_segments"]
        )
        return games_selection

    async def cancel_stream(self):
        stream_plan = load_json("stream_plan.json")

        for segment, data in stream_plan.items():
            if segment.startswith("segment"):

                if data["segment_id"] == None:
                    return "failed"

                await self.twitch_client.delete_channel_stream_schedule_segment(
                    broadcaster_id=self.broadcaster.id,
                    stream_segment_id=data["segment_id"],
                )

        self.make_empty_schedule()

        return "complete"

    def make_empty_schedule(self):
        default_stream_plan = {
            "time": None,
            "schedule_position": None,
        }

        segment_to_make = 1

        while segment_to_make <= self.config["scheduler"]["stream_segments"]:
            segment = {
                f"segment{segment_to_make}": {
                    "start_timecode": None,
                    "title": None,
                    "category": None,
                    "duration": None,
                    "segment_id": None,
                    "run_ad_after_segment": True,
                    "scheduled_start_time": None,
                }
            }

            default_stream_plan.update(segment)
            segment_to_make += 1

        save_json("stream_plan.json", default_stream_plan)

    async def build_schedule(self, time_stamp: int):
        games = self.choose_games()

        saved_categories = load_json("saved_categories.json")
        stream_plan = load_json("stream_plan.json")

        stream_datetime = datetime.fromtimestamp(time_stamp)

        stream_plan["time"] = time_stamp

        message = f"Here is the suggested stream for <t:{time_stamp}:F>:\n\n"
        segment = 1

        while segment <= self.config["scheduler"]["stream_segments"]:
            category_id = games[segment - 1]
            game_name = saved_categories[category_id]["game_name"]
            title = saved_categories[category_id]["last_title_used"]

            stream_plan[f"segment{segment}"]["title"] = title
            stream_plan[f"segment{segment}"]["start_timecode"] = None
            stream_plan[f"segment{segment}"]["category"] = category_id
            stream_plan[f"segment{segment}"]["duration"] = self.config["scheduler"][
                "default_segment_duration"
            ]
            stream_plan[f"segment{segment}"]["run_ad_after_segment"] = True
            stream_plan[f"segment{segment}"]["scheduled_start_time"] = int(
                stream_datetime.timestamp()
            )

            await self.twitch_client.create_channel_stream_schedule_segment(
                broadcaster_id=self.broadcaster.id,
                start_time=stream_datetime,
                timezone=self.config["scheduler"]["timezone_of_broadcasts"],
                is_recurring=False,
                duration=str(self.config["scheduler"]["default_segment_duration"]),
                category_id=category_id,
                title=title,
            )

            message += f"Segment {segment}: {game_name} \n"
            message += f"Title of stream: {title}\n"

            stream_datetime += timedelta(
                minutes=self.config["scheduler"]["default_segment_duration"]
            )
            segment += 1

        stream_datetime = datetime.fromtimestamp(time_stamp)
        twitch_schedule: ChannelStreamSchedule = (
            await self.twitch_client.get_channel_stream_schedule(
                broadcaster_id=self.broadcaster.id, start_time=stream_datetime
            )
        )

        segment = 1

        while segment <= self.config["scheduler"]["stream_segments"]:
            stream_plan[f"segment{segment}"]["segment_id"] = twitch_schedule.segments[
                segment - 1
            ].id

            segment += 1

        save_json("stream_plan.json", stream_plan)

        files = await self.get_box_art(games)

        channel = self.discord_client.get_channel(
            self.config["scheduler"]["setup_channel"]
        )
        await channel.send(content=message, files=files)

    async def set_schedule_position(self, position: int | None = None):
        stream_plan = load_json("stream_plan.json")
        stream_plan["schedule_position"] = position
        saved_categories = load_json("saved_categories.json")

        if position is not None:
            if not 1 <= position <= self.config["scheduler"]["stream_segments"]:
                return f'These streams are only {self.config["scheduler"]["stream_segments"]} segments long'

            await self.twitch_client.modify_channel_information(
                self.broadcaster.id,
                game_id=stream_plan[f"segment{position}"]["category"],
                title=stream_plan[f"segment{position}"]["title"],
            )

            save_json("stream_plan.json", stream_plan)

            if self.obs_client:
                status = self.obs_client.get_record_status()

                if status.output_active:
                    self.set_segment_timecode()

            return f'Stream information updated\nTitle: {stream_plan[f"segment{position}"]["title"]} Category:{saved_categories[stream_plan[f"segment{position}"]["category"]]["game_name"]}'

        save_json("stream_plan.json", stream_plan)

    async def incremnt_schedule_position(self, ad_length: int | None = None) -> str:
        stream_plan = load_json("stream_plan.json")
        saved_categories = load_json("saved_categories.json")

        if (
            stream_plan["schedule_position"]
            >= self.config["scheduler"]["stream_segments"]
        ):
            return "You have reached the end of the stream schedule"

        stream_plan["schedule_position"] += 1

        if self.config["scheduler"]["segment_start_alert"]:

            game_data = await first(
                self.twitch_client.get_games(
                    game_ids=[
                        stream_plan[f"segment{stream_plan['schedule_position']}"][
                            "category"
                        ]
                    ]
                )
            )

            self.segment_embed = discord.Embed(title="New Segment Started")
            self.segment_embed.add_field(
                name="Title of Stream",
                value=stream_plan[f"segment{stream_plan['schedule_position']}"][
                    "title"
                ],
            )
            self.segment_embed.add_field(
                name="Game Name", value=game_data.name, inline=False
            )
            self.segment_embed.set_image(
                url=game_data.box_art_url.replace("{width}", "300").replace(
                    "{height}", "400"
                )
            )

            asyncio.run_coroutine_threadsafe(
                self.send_segment_alert(),
                self.discord_client.loop,
            )

        await self.twitch_client.modify_channel_information(
            self.broadcaster.id,
            game_id=stream_plan[f"segment{stream_plan['schedule_position']}"][
                "category"
            ],
            title=stream_plan[f"segment{stream_plan['schedule_position']}"]["title"],
        )

        save_json("stream_plan.json", stream_plan)

        if self.obs_client:
            status = self.obs_client.get_record_status()

            if status.output_active:
                self.set_segment_timecode()

        if ad_length is not None:
            if ad_length not in VALID_AD_LENGTHS:
                return "Advancing Schedule\nInvalid ad break length. Must be 0, 30, 60, 90, 120, 150, or 180"

            if ad_length == 0:
                return "Advancing Schedule and skipping commercial break"

            if self.is_live:
                if (
                    self.config["scheduler"]["run_ads"]
                    and stream_plan[f"segment{stream_plan['schedule_position']-1}"][
                        "run_ad_after_segment"
                    ]
                ):
                    await self.twitch_client.start_commercial(
                        self.broadcaster.id, int(ad_length)
                    )
                else:
                    return "Advancing Schedule\nBot is not allowed to run ads. Use /set_run_ads in discord to change this"
            else:
                return "Streamer is not live"
        else:
            if self.is_live:
                if (
                    self.config["scheduler"]["run_ads"]
                    and stream_plan[f"segment{stream_plan['schedule_position']-1}"][
                        "run_ad_after_segment"
                    ]
                ):
                    await self.twitch_client.start_commercial(
                        self.broadcaster.id, self.config["scheduler"]["ad_break_length"]
                    )
                else:
                    return "Advancing Schedule\nBot is not allowed to run ads. Use /set_run_ads in discord to change this"
            else:
                return "Streamer is not live"
        segment = f"segment{stream_plan['schedule_position']}"

        return (
            f"Stream information updated\n"
            f"Title: {stream_plan[segment]['title']} "
            f"Category: {saved_categories[stream_plan[segment]['category']]['game_name']}"
        )

    def get_next_stream_datetime(self) -> datetime:
        now = datetime.now()
        today = now.weekday()

        best_datetime = None

        for day_name, data in self.config["scheduler"]["stream_days"].items():
            target_weekday = WEEKDAYS[day_name]

            days_ahead = (target_weekday - today) % 7

            candidate = now + timedelta(days=days_ahead)
            candidate = candidate.replace(
                hour=data["hour"],
                minute=data["minute"],
                second=0,
                microsecond=0,
            )

            # If today's stream time already passed, use next week.
            if candidate <= now:
                candidate += timedelta(days=7)

            if best_datetime is None or candidate < best_datetime:
                best_datetime = candidate

        return best_datetime

    # Twitch Event Callbacks
    async def twitch_ready(self, ready_event: EventData):
        print("### Twitch Client Ready ###")
        await ready_event.chat.join_room(self.config["twitch"]["channel_name"])

    # Twithc Command Callbacks
    async def advence_schedule(self, cmd: ChatCommand):
        if not self.is_live:
            return await cmd.reply("Streamer not live")

        if self.config["scheduler"]["segment_ending_warning"]:
            self.warning_sent = False
            self.segment_started_at = datetime.now()

            if not self.segment_timer.is_running():
                self.segment_timer.start()

        if not cmd.user.mod and cmd.user.id != self.broadcaster.id:
            return await cmd.reply("You need to be a mod to use this command")
        if cmd.parameter:
            result = await self.incremnt_schedule_position(ad_length=int(cmd.parameter))
        else:
            result = await self.incremnt_schedule_position()

        await cmd.reply(result)

    async def change_scheduler_position(self, cmd: ChatCommand):
        if not self.is_live:
            return await cmd.reply("Streamer not live")

        if self.config["scheduler"]["segment_ending_warning"]:
            self.warning_sent = False
            self.segment_started_at = datetime.now()

            if not self.segment_timer.is_running():
                self.segment_timer.start()

        if not cmd.user.mod and cmd.user.id != self.broadcaster.id:
            return await cmd.reply("You need to be a mod to use this command")

        if cmd.parameter:
            result = await self.set_schedule_position(int(cmd.parameter))

            return await cmd.reply(result)

        await cmd.reply(
            f'Please enter a segment number to jump to from 1 to {self.config["scheduler"]["stream_segments"]}'
        )

    # Auto complete functions
    async def twitch_category_search_autocomlete(
        self, ctx: discord.AutocompleteContext
    ):
        if not ctx.value:
            return []

        if len(ctx.value) < 5:
            return []

        options = []

        async for category in self.twitch_client.search_categories(ctx.value, first=10):
            options.append(discord.OptionChoice(name=category.name, value=category.id))

        return options

    async def get_saved_categories(self, ctx: discord.AutocompleteContext):
        game_ids: dict = load_json("saved_categories.json")

        return [
            discord.OptionChoice(name=data["game_name"], value=category_id)
            for category_id, data in game_ids.items()
            if ctx.value.lower() in data["game_name"].lower()
        ]

    async def get_timezones_autocomplete(self, ctx: discord.AutocompleteContext):
        return [
            discord.OptionChoice(name=timezone, value=timezone)
            for timezone in available_timezones()
            if ctx.value.lower() in timezone.lower()
        ]

    async def get_segments_autocomplete(self, ctx: discord.AutocompleteContext):
        stream_plan = load_json("stream_plan.json")
        saved_categories = load_json("saved_categories.json")

        return [
            discord.OptionChoice(
                name=f'{segment} - Game: {truncate_title(saved_categories[stream_plan[segment]["category"]]["game_name"])}',
                value=segment,
            )
            for segment in stream_plan
            if segment.startswith("segment")
        ]

    async def get_saved_segments_autocomplete(self, ctx: discord.AutocompleteContext):
        saved_segments = load_json("saved_segments.json")
        saved_categories = load_json("saved_categories.json")

        return [
            discord.OptionChoice(
                name=f"{truncate_title(data['title'], 25)} | {truncate_title(saved_categories[data['category']]['game_name'], 25)}",
                value=segment,
            )
            for segment, data in saved_segments.items()
        ]

    async def get_stream_days_autocomplete(self, ctx: discord.AutocompleteContext):
        if not self.config["scheduler"]["stream_days"]:
            return [
                discord.OptionChoice(
                    name="No days to remove", value="No days to remove"
                )
            ]

        return [
            discord.OptionChoice(
                name=f'{day_name} at {data["hour"]:02}:{data["minute"]:02}',
                value=day_name,
            )
            for day_name, data in self.config["scheduler"]["stream_days"].items()
        ]

    # DISCORD COMMANDS

    # Settings
    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_obs_intergration(
        self,
        ctx: discord.ApplicationContext,
        ip_address=discord.commands.Option(
            str,
            description="The ip address of you streaming PC on your local network",
            required=True,
        ),
        password=discord.commands.Option(
            str, description="The password of your obs websocket server", required=True
        ),
        port=discord.commands.Option(
            int,
            description="The port number of your obs websocket server",
            required=False,
        ),
    ):

        await ctx.defer()

        self.config["scheduler"]["obs_intergration"]["ip_address"] = ip_address
        self.config["scheduler"]["obs_intergration"]["password"] = password

        if port is not None:
            self.config["scheduler"]["obs_intergration"]["port"] = port

        save_json("config.json", self.config)

        await ctx.respond("OBS intergration settings have been set")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_live_alert(
        self,
        ctx: discord.ApplicationContext,
        send_alert=discord.commands.Option(bool, required=True, choices=[True, False]),
        mention_role: discord.Role = discord.commands.Option(
            discord.Role, required=False
        ),
    ):
        await ctx.defer()

        self.config["scheduler"]["mention_role"] = mention_role.id
        self.config["scheduler"]["send_live_alert"] = send_alert

        save_json("config.json", self.config)

        await ctx.respond("config Updated")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_bot_channel(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        self.config["scheduler"]["setup_channel"] = ctx.channel_id
        save_json("config.json", self.config)

        embed = self.make_config_display_embed()

        await ctx.respond(f"Set setup channel to {ctx.channel.name}", embed=embed)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_alerts_channel(
        self, ctx: discord.ApplicationContext, channel: discord.TextChannel
    ):
        await ctx.defer()

        self.config["scheduler"]["alerts_channel"] = channel.id
        save_json("config.json", self.config)

        await ctx.respond(f"Set the alerts channel to {channel.name}")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_stream_segments(self, ctx: discord.ApplicationContext, segments: int):
        await ctx.defer()

        if self.is_live:
            return await ctx.respond("Cannot do this while streamer is live.")

        self.config["scheduler"]["stream_segments"] = segments
        save_json("config.json", self.config)

        self.make_empty_schedule()

        await ctx.respond(f"Scheduled streams are now {segments} segments long")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_ad_break_length(
        self,
        ctx: discord.ApplicationContext,
        length=discord.commands.Option(
            int,
            "Length of the ad break",
            required=True,
            choices=[30, 60, 90, 120, 150, 180],
        ),
    ):
        await ctx.defer()

        self.config["scheduler"]["ad_break_length"] = length
        save_json("config.json", self.config)

        await ctx.respond(f"Ad breaks between segments will be {length} seconds long")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_run_ads(
        self,
        ctx: discord.ApplicationContext,
        run_ads=discord.commands.Option(bool, required=True, choices=[True, False]),
    ):
        await ctx.defer()
        if self.broadcaster.broadcaster_type not in ADS_SUPPORTED:
            return await ctx.respond(
                "Streamer must be an affiliate or a partner inorder for the shceduler to run ads"
            )

        self.config["scheduler"]["run_ads"] = run_ads
        save_json("config.json", self.config)

        await ctx.respond("Config updated")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_game_cooldown_days(self, ctx: discord.ApplicationContext, days: int):
        await ctx.defer()

        self.config["scheduler"]["game_cooldown_days"] = days
        save_json("config.json", self.config)

        await ctx.respond(
            f"The scheduler will wait {days} days before a game will be automatically scheduled for a stream"
        )

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def save_category(
        self,
        ctx: discord.ApplicationContext,
        search=discord.commands.Option(
            str, autocomplete=twitch_category_search_autocomlete_wrapper, required=True
        ),
    ):
        await ctx.defer()

        game_data = await first(self.twitch_client.get_games(game_ids=[search]))

        saved_categories = load_json("saved_categories.json")

        if game_data.name in saved_categories:
            return await ctx.respond(f"{game_data.name} is already saved")

        saved_game = {
            f"{game_data.id}": {
                "game_name": game_data.name,
                "last_title_used": f"Let's Play {game_data.name}",
                "last_played_on_stream": 1777622400,
            }
        }

        saved_categories.update(saved_game)

        save_json("saved_categories.json", saved_categories)

        embed = discord.Embed(title="Saved Game to List")
        embed.add_field(name="Title", value=game_data.name)
        embed.add_field(name="Twitch ID", value=game_data.id, inline=False)
        embed.set_image(
            url=game_data.box_art_url.replace("{width}", "300").replace(
                "{height}", "400"
            )
        )

        await ctx.respond(embed=embed)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_stream_days(
        self,
        ctx: discord.ApplicationContext,
        day=discord.commands.Option(
            str,
            description="Use of day adds it to stream days, adjust hour and minute to specify the time you stream on that day",
            required=False,
            choices=[
                "sunday",
                "monday",
                "tuesday",
                "wednesday",
                "thursday",
                "friday",
                "saturday",
            ],
        ),
        set_as_default=discord.commands.Option(
            bool,
            description="Would you like the time you enter to be the default for the days that you stream?",
            required=False,
            choices=[True, False],
        ),
        hour=discord.commands.Option(
            int,
            description="The hour that you usually stream in 24 hour format (0 to 23)",
            required=False,
        ),
        minute=discord.commands.Option(int, required=False, choices=[0, 15, 30, 45]),
    ):
        await ctx.defer()

        response = ""

        h = self.config["scheduler"]["default_stream_time_hour"]
        m = self.config["scheduler"]["default_stream_time_minute"]

        if hour is not None:
            h = hour
        if minute is not None:
            m = minute

        if day:
            self.config["scheduler"]["stream_days"][day] = {}
            self.config["scheduler"]["stream_days"][day]["hour"] = h
            self.config["scheduler"]["stream_days"][day]["minute"] = m

            save_json("config.json", self.config)

            return await ctx.respond(
                f"Scheduled streams for {day} will go live at {h:02}:{m:02}"
            )

        if set_as_default:
            self.config["scheduler"]["default_stream_time_hour"] = h
            self.config["scheduler"]["default_stream_time_minute"] = m

            save_json("config.json", self.config)

        await ctx.respond(f"Scheduled streams will go live at {h:02}:{m:02}")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def remove_stream_days(
        self,
        ctx: discord.ApplicationContext,
        day=discord.commands.Option(
            str,
            description="The day of your schedule you would like to remove",
            required=True,
            autocomplete=get_stream_days_autocomplete_wrapper,
        ),
    ):
        if day == "No days to remove":
            return await ctx.respond("No days to remove")

        del self.config["scheduler"]["stream_days"][day]

        save_json("config.json", self.config)

        await ctx.respond(f"Removed {day} from the scheduler")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_timezone(
        self,
        ctx: discord.ApplicationContext,
        timezone=discord.commands.Option(
            str,
            required=True,
            description="The Time zone where the broadcasts take place in",
            autocomplete=get_timezones_autocomplete_wrapper,
        ),
    ):
        await ctx.defer()
        self.config["scheduler"]["timezone_of_broadcasts"] = timezone
        save_json("config.json", self.config)

        await ctx.respond(f"Timezone of broadcasts has been set to {timezone}")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_auto_schedule_nearest(
        self,
        ctx: discord.ApplicationContext,
        auto_schedule_nearest=discord.commands.Option(
            bool,
            required=True,
            description="Would you like to schedule the next stream after each broadcast",
            choices=[True, False],
        ),
    ):
        await ctx.defer()

        self.config["scheduler"]["auto_schedule_nearest"] = auto_schedule_nearest
        save_json("config.json", self.config)

        await ctx.respond("Config updated")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_save_schedules(
        self,
        ctx: discord.ApplicationContext,
        save_schedules=discord.commands.Option(
            bool,
            required=True,
            description="Weather or not the scheduler saves stream plans in data/past_streams and sends them in discord",
            choices=[True, False],
        ),
    ):
        await ctx.defer()

        self.config["scheduler"]["save_schedules"] = save_schedules
        save_json("config.json", self.config)

        await ctx.respond("Config Updated")

    @discord.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_segment_ending_alert(
        self,
        ctx: discord.ApplicationContext,
        enabled=discord.commands.Option(bool, required=True, choices=[True, False]),
        time_remaining=discord.commands.Option(int, required=False),
    ):
        await ctx.defer()

        self.config["scheduler"]["segment_ending_warning"] = enabled

        if time_remaining is not None:
            self.config["scheduler"]["warning_minutes"] = time_remaining

        save_json("config.json")

        await ctx.respond("Config updated")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def save_segment(
        self,
        ctx: discord.ApplicationContext,
        segment=discord.commands.Option(
            str,
            description="Segment to modify",
            required=True,
            autocomplete=get_segments_autocomplete_wrapper,
        ),
    ):
        await ctx.defer()

        saved_segments = load_json("saved_segments.json")
        stream_plan = load_json("stream_plan.json")

        saved_segment = {
            "title": stream_plan[segment]["title"],
            "category": stream_plan[segment]["category"],
            "duration": stream_plan[segment]["duration"],
            "run_ad_after_segment": stream_plan[segment]["run_ad_after_segment"],
        }

        saved_segments[f"{stream_plan[segment]['title']}"] = saved_segment

        save_json("saved_segments.json", saved_segments)

        await ctx.respond("Segment Saved")

    # Schedule Modification
    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def use_saved_segment(
        self,
        ctx: discord.ApplicationContext,
        old=discord.commands.Option(
            str,
            description="Segment to replace",
            required=True,
            autocomplete=get_segments_autocomplete_wrapper,
        ),
        new=discord.commands.Option(
            str,
            description="The saved segment you would like to use",
            required=True,
            autocomplete=get_saved_segments_autocomplete_wrapper,
        ),
    ):

        await ctx.defer()

        stream_plan = load_json("stream_plan.json")
        saved_segments = load_json("saved_segments.json")

        if self.is_live:
            if stream_plan["schedule_position"] is not None:
                if stream_plan["schedule_position"] >= int(old.replace("segment", "")):
                    return await ctx.respond(
                        "Please select an upcoming segment. Modification of a previous segment while live will result in corrunption of the schedule"
                    )

        stream_plan[old]["title"] = saved_segments[new]["title"]
        stream_plan[old]["category"] = saved_segments[new]["category"]
        stream_plan[old]["duration"] = saved_segments[new]["duration"]
        stream_plan[old]["run_ad_after_segment"] = saved_segments[new][
            "run_ad_after_segment"
        ]

        save_json("stream_plan.json", stream_plan)

        stream_datetime = datetime.fromtimestamp(stream_plan["time"])
        segment_index = 1

        while segment_index <= self.config["scheduler"]["stream_segments"]:
            await self.twitch_client.update_channel_stream_schedule_segment(
                broadcaster_id=self.broadcaster.id,
                stream_segment_id=stream_plan[f"segment{segment_index}"]["segment_id"],
                duration=str(stream_plan[f"segment{segment_index}"]["duration"]),
                start_time=stream_datetime,
                title=stream_plan[f"segment{segment_index}"]["title"],
                category_id=stream_plan[f"segment{segment_index}"]["category"],
            )

            stream_datetime += timedelta(
                minutes=stream_plan[f"segment{segment_index}"]["duration"]
            )
            segment_index += 1

        await ctx.respond("Schedule Updated")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def create_segment(
        self,
        ctx: discord.ApplicationContext,
        category=discord.commands.Option(
            str,
            description="New category of the segment",
            required=True,
            autocomplete=saved_categories_autocomplete_wrapper,
        ),
        title=discord.commands.Option(
            str, description="New title of the segment", required=True
        ),
        duration=discord.commands.Option(
            int,
            description="Duration of the segment in minutes",
            required=True,
            min_value=30,
            max_value=1380,
        ),
        run_ad_after_segment=discord.commands.Option(
            bool,
            description="Weather or not an ad is played automatically after the segment when using !as in Twitch chat",
            choices=[True, False],
            required=True,
        ),
    ):

        await ctx.defer()

        saved_segments = load_json("saved_segments.json")
        saved_categories = load_json("saved_categories.json")

        saved_segment = {
            "title": title,
            "category": category,
            "duration": duration,
            "run_ad_after_segment": run_ad_after_segment,
        }

        saved_segments[title] = saved_segment

        save_json("saved_segments.json", saved_segments)

        embed = discord.Embed(title="Saved Segment")
        embed.add_field(name="Title", value=title)
        embed.add_field(name="Category", value=saved_categories[category]["game_name"])
        embed.add_field(name="Duration", value=f"{duration} minutes")
        embed.add_field(name="Run Ad After Segment", value=run_ad_after_segment)

        await ctx.respond(embed=embed)

    @commands.slash_command(
        description="Use this to modify a segment if the schedule. Can be used while live ONLY SELECT AN UPCOMING SEGMENT"
    )
    @discord.default_permissions(administrator=True)
    async def modify_segment(
        self,
        ctx: discord.ApplicationContext,
        segment=discord.commands.Option(
            str,
            description="Segment to modify",
            required=True,
            autocomplete=get_segments_autocomplete_wrapper,
        ),
        category=discord.commands.Option(
            str,
            description="New category of the segment",
            required=False,
            autocomplete=saved_categories_autocomplete_wrapper,
        ),
        title=discord.commands.Option(
            str, description="New title of the segment", required=False, default=None
        ),
        duration=discord.commands.Option(
            int,
            description="Duration of the segment in minutes",
            required=False,
            min_value=30,
            max_value=1380,
        ),
        announe_change=discord.commands.Option(
            bool,
            description="Would you like to announce the change(s)to the alerts channel",
            required=False,
            choices=[True, False],
        ),
        run_ad_after_segment=discord.commands.Option(
            bool,
            description="Weather or not an ad is played automatically after the segment when using !as in Twitch chat",
            choices=[True, False],
            required=False,
        ),
    ):
        await ctx.defer()

        stream_plan = load_json("stream_plan.json")

        if self.is_live:
            if stream_plan["schedule_position"] is not None:
                if stream_plan["schedule_position"] >= int(
                    segment.replace("segment", "")
                ):
                    return await ctx.respond(
                        "Please select an upcoming segment. Modification of a previous segment while live will result in corrunption of the schedule"
                    )

        saved_categories = load_json("saved_categories.json")

        category_id = stream_plan[segment]["category"]

        if category:
            category_id = category
            stream_plan[segment]["category"] = category_id
            stream_plan[segment]["title"] = saved_categories[category_id][
                "last_title_used"
            ]

        if title:
            stream_plan[segment]["title"] = title
            saved_categories[category_id]["last_title_used"] = title

        if run_ad_after_segment is not None:
            stream_plan[segment]["run_ad_after_segment"] = run_ad_after_segment

        await self.twitch_client.update_channel_stream_schedule_segment(
            broadcaster_id=self.broadcaster.id,
            stream_segment_id=stream_plan[segment]["segment_id"],
            title=stream_plan[segment]["title"],
            category_id=stream_plan[segment]["category"],
        )

        if duration:
            old_duration = stream_plan[segment]["duration"]
            new_duration = duration
            moving_later = new_duration > old_duration

            stream_plan[segment]["duration"] = duration

            updates = []

            stream_datetime = datetime.fromtimestamp(stream_plan["time"])

            for i in range(1, self.config["scheduler"]["stream_segments"] + 1):
                updates.append(
                    {
                        "segment_id": stream_plan[f"segment{i}"]["segment_id"],
                        "start_time": stream_datetime,
                        "duration": stream_plan[f"segment{i}"]["duration"],
                    }
                )

                stream_datetime += timedelta(
                    minutes=stream_plan[f"segment{i}"]["duration"]
                )

            if moving_later:
                updates = reversed(updates)

            for update in updates:
                await self.twitch_client.update_channel_stream_schedule_segment(
                    broadcaster_id=self.broadcaster.id,
                    stream_segment_id=update["segment_id"],
                    start_time=update["start_time"],
                    duration=str(update["duration"]),
                )

        save_json("stream_plan.json", stream_plan)
        save_json("saved_categories.json", saved_categories)

        game_data = await first(self.twitch_client.get_games(game_ids=[category_id]))

        embed = discord.Embed(title=f"{segment} Updated")
        embed.add_field(name="Title of Stream", value=stream_plan[segment]["title"])
        embed.add_field(name="Game Name", value=game_data.name, inline=False)
        embed.add_field(
            name="Duration", value=f"{stream_plan[segment]['duration']} minutes"
        )
        embed.set_image(
            url=game_data.box_art_url.replace("{width}", "300").replace(
                "{height}", "400"
            )
        )

        if announe_change:
            await self.send_schedule_alert(modified=True)

        await ctx.respond(embed=embed)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def change_stream_time(
        self,
        ctx: discord.ApplicationContext,
        date=discord.Option(str, description="YYYY-MM-DD", required=True),
        time=discord.Option(str, description="HH:MM", required=True),
    ):
        if self.is_live:
            return await ctx.respond("Cannot do this while streamer is live.")

        await ctx.defer()
        try:
            date_time = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M")
        except:
            return await ctx.respond(
                "Failed to change stream schedule. Check the date and time you entered please :/"
            )

        stream_plan = load_json("stream_plan.json")

        stream_plan["time"] = int(date_time.timestamp())

        stream_datetime = datetime.fromtimestamp(stream_plan["time"])

        segment_index = 1

        while segment_index <= self.config["scheduler"]["stream_segments"]:
            await self.twitch_client.update_channel_stream_schedule_segment(
                broadcaster_id=self.broadcaster.id,
                stream_segment_id=stream_plan[f"segment{segment_index}"]["segment_id"],
                duration=str(stream_plan[f"segment{segment_index}"]["duration"]),
                start_time=stream_datetime,
            )

            stream_datetime += timedelta(
                minutes=stream_plan[f"segment{segment_index}"]["duration"]
            )
            segment_index += 1

        await ctx.respond(
            f"The scheduled stream will go live at\n<t:{int(date_time.timestamp())}:F>"
        )

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def clear_schedule(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        result = await self.cancel_stream()

        if result == "failed":
            return await ctx.respond("No scheduled segments to clear")

        await ctx.respond(
            "Your stream plan has been wipped and the matching Twitch schedule segments have been removed"
        )

    # Informatino Displays
    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def view_saved_categories(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        saved_categories = load_json("saved_categories.json")

        embeds = []
        embed = discord.Embed(title="Saved Games/Categories")
        field_count = 0
        page = 1
        char_count = len(embed.title)

        for category, data in saved_categories.items():

            field_chars = len(data["game_name"]) + len(data["last_title_used"] or "")

            if field_count == 25 or char_count + field_chars > 5500:
                embeds.append(embed)
                page += 1
                embed = discord.Embed(title=f"Saved Games/Categories (Page {page})")
                field_count = 0
                char_count = len(embed.title)

            embed.add_field(
                name=data["game_name"], value=data["last_title_used"], inline=False
            )
            field_count += 1
            char_count += field_chars

        if field_count > 0:
            embeds.append(embed)

        for i in range(0, len(embeds), 10):
            if i == 0:
                await ctx.respond(embeds=embeds[i : i + 10])
            else:
                await ctx.followup.send(embeds=embeds[i : i + 10])

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def view_saved_segments(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        saved_segments = load_json("saved_segments.json")
        saved_categories = load_json("saved_categories.json")

        embeds = []
        embed = discord.Embed(title="Saved Games/Categories")
        field_count = 0
        page = 1
        char_count = len(embed.title)

        for category, data in saved_segments.items():

            field_chars = len(f"{data['title']} ({data['duration']} minutes)") + len(
                saved_categories[data["category"]]["game_name"] or ""
            )

            if field_count == 25 or char_count + field_chars > 5500:
                embeds.append(embed)
                page += 1
                embed = discord.Embed(title=f"Saved Games/Categories (Page {page})")
                field_count = 0
                char_count = len(embed.title)

            embed.add_field(
                name=f"{data['title']} ({data['duration']} minutes)",
                value=saved_categories[data["category"]]["game_name"],
                inline=False,
            )
            field_count += 1
            char_count += field_chars

        if field_count > 0:
            embeds.append(embed)

        for i in range(0, len(embeds), 10):
            if i == 0:
                await ctx.respond(embeds=embeds[i : i + 10])
            else:
                await ctx.followup.send(embeds=embeds[i : i + 10])

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def display_config(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        embed = self.make_config_display_embed()

        await ctx.respond(embed=embed)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def view_schedule(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        saved_categories = load_json("saved_categories.json")
        stream_plan = load_json("stream_plan.json")

        message = f"Here is the stream plan for <t:{stream_plan['time']}:F>:\n\n"

        games = []

        for segment, data in stream_plan.items():
            if segment.startswith("segment"):
                games.append(data["category"])

        segment = 1

        while segment <= self.config["scheduler"]["stream_segments"]:
            category_id = games[segment - 1]
            game_name = saved_categories[category_id]["game_name"]
            title = saved_categories[category_id]["last_title_used"]
            duration = stream_plan[f"segment{segment}"]["duration"]

            message += f"Segment {segment}: {game_name} ({str(duration)} minutes)\n"
            message += f"Title of stream: {title}\n"

            segment += 1

        files = await self.get_box_art(games)

        channel = self.discord_client.get_channel(
            self.config["scheduler"]["setup_channel"]
        )

        await ctx.respond(content=message, files=files)

    # Manual Triggers
    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def trigger_blastoff(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        await self.blastoff()

        await ctx.respond("Sending live alert...")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def trigger_build_schedule(
        self,
        ctx: discord.ApplicationContext,
        date=discord.Option(str, description="YYYY-MM-DD", required=True),
        time=discord.Option(str, description="HH:MM", required=True),
    ):
        if self.is_live:
            return await ctx.respond("Cannot build a schedule while streamer is live.")

        await ctx.defer()

        try:
            date_time = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M")
        except:
            return await ctx.respond(
                "Failed to schedule stream. Check the date and time you entered please :/"
            )

        if date_time <= datetime.now():
            return await ctx.respond(
                "The date entered is in the past, scheduled streams must happen in the future"
            )

        await self.build_schedule(int(date_time.timestamp()))

        await ctx.respond("Planning schedule...")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def announce_schedule(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        await self.send_schedule_alert(modified=False)

        await ctx.respond("Announcing stream")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def schedule_next_stream(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        if self.is_live:
            return await ctx.respond("Cannot build a schedule while streamer is live.")

        if not self.config["scheduler"]["stream_days"]:
            return await ctx.respond(
                "Unable to schedule next stream, stream days is empty. Use /set_stream_days to add days"
            )

        dt = self.get_next_stream_datetime()

        await self.build_schedule(int(dt.timestamp()))

        await ctx.respond("Scheduling stream")

    # Discord Events
    @commands.Cog.listener()
    async def on_ready(self):
        ensure_json("config.json")
        self.config = load_json("config.json")

        if "twitch" not in self.config:
            self.twitch_setup()

        if "scheduler" not in self.config:
            self.config.update(DEFAULT_SCHEDULER_CONFIG)
            save_json("config.json", self.config)

            print(
                "Timezone of broadcasts has been set to this machines's timezone.\n"
                "If broadcasts occur in a different timezone, use /set_timezone"
            )

            ensure_json("saved_categories.json")
            ensure_json("saved_segments.json")
            ensure_json("stream_plan.json")

            self.make_empty_schedule()
            print("### Scheduler ready for setup ###")
            print(
                "In your Discord server, go to the channel you want to setup the bot and where it "
                "sends suggested stream plans and use /set_bot_channel\n then use /set_alerts_channel"
            )

        await self.twitch_login()

        if self.started_live_check:
            pass
        else:
            self.live_check.start()

    # Background Task Loops
    @tasks.loop(seconds=5)
    async def live_check(self):
        self.started_live_check = True
        # Put this in a try except

        stream_data = await first(
            self.twitch_client.get_streams(user_id=[self.broadcaster.id])
        )

        currently_live = stream_data is not None

        if currently_live != self.is_live:
            self.is_live = currently_live

            if currently_live:

                if self.stream_end_task:
                    self.stream_end_task.cancel()
                    self.stream_end_task = None

                if self.config["scheduler"]["send_live_alert"]:
                    await self.set_schedule_position(1)

                    await self.blastoff()

                    if self.config["scheduler"]["segment_ending_warning"]:
                        self.warning_sent = False
                        self.segment_started_at = datetime.now()

                        if not self.segment_timer.is_running():
                            self.segment_timer.start()

                if (
                    self.config["scheduler"]["obs_intergration"]["ip_address"]
                    is not None
                ):
                    self.obs_client = obs.ReqClient(
                        host=self.config["scheduler"]["obs_intergration"]["ip_address"],
                        port=self.config["scheduler"]["obs_intergration"]["port"],
                        password=self.config["scheduler"]["obs_intergration"][
                            "password"
                        ],
                        timeout=3,
                    )

                    status = self.obs_client.get_record_status()

                    if status.output_active:
                        self.set_segment_timecode()
                    else:
                        channel = self.discord_client.get_channel(
                            self.config["scheduler"]["setup_channel"]
                        )
                        await channel.send(
                            "OBS integration is enabled but a recording is not in progress.\n"
                            "To save timecodes to stream plan file next time, stream while recording or enable Automatically record when streaming in OBS settings."
                        )

            else:
                self.stream_end_task = asyncio.run_coroutine_threadsafe(
                    self.finish_broadcast(),
                    self.discord_client.loop,
                )

    @tasks.loop(seconds=10)
    async def segment_timer(self):
        if not self.is_live:
            return

        stream_plan = load_json("stream_plan.json")

        position = stream_plan["schedule_position"]

        started = self.segment_started_at

        elapsed = datetime.now() - started

        remaining = (
            timedelta(minutes=stream_plan[f"segment{position}"]["duration"]) - elapsed
        )

        if (
            remaining.total_seconds()
            <= self.config["scheduler"]["warning_minutes"] * 60
            and not self.warning_sent
        ):
            self.warning_sent = True

            channel = self.discord_client.get_channel(
                self.config["scheduler"]["setup_channel"]
            )
            await channel.send("15 Minutes remaining in segment")

        if remaining.total_seconds() <= 0:

            channel = self.discord_client.get_channel(
                self.config["scheduler"]["setup_channel"]
            )
            await channel.send(
                "Segment is scheduled to end now.\nConsider wrapping up current task and advancing the schedule with !as in your Twitch chat"
            )

            self.segment_timer.stop()

    async def send_segment_alert(self):
        channel = self.discord_client.get_channel(
            self.config["scheduler"]["alerts_channel"]
        )

        if channel is None:
            print("Segment alert channel not found")
            return

        await channel.send(
            "@everyone",
            embed=self.segment_embed,
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )

    async def finish_broadcast(self):
        await asyncio.sleep(300)

        channel = self.discord_client.get_channel(
            self.config["scheduler"]["setup_channel"]
        )

        await self.set_schedule_position(None)

        if self.obs_client is not None:
            self.obs_client.disconnect()
            self.obs_client = None

        stream_plan = load_json("stream_plan.json")

        if self.config["scheduler"]["save_schedules"]:
            now = datetime.now()

            past_streams_path = Path("data/past_streams")
            past_streams_path.mkdir(exist_ok=True)

            with open(
                f"data/past_streams/{now.year}-{now.month}-{now.day}.json", "w"
            ) as file:
                json.dump(stream_plan, file, indent=4)

            file = discord.File(
                f"data/past_streams/{now.year}-{now.month}-{now.day}.json"
            )

            await channel.send(content="Here is the saved stream plan file", file=file)

        if self.config["scheduler"]["auto_schedule_nearest"]:
            if not self.config["scheduler"]["stream_days"]:
                return await channel.send(
                    "No days configured in the scheduler\n"
                    "Use /set_stream_days to add days"
                )

            dt = self.get_next_stream_datetime()
            return await self.build_schedule(int(dt.timestamp()))

        self.stream_finished = True

        await channel.send(
            "Stream finished.\n"
            "If you have used /set_stream_days to add days to the scheduler, you can use /schedule_next_stream to schedule the next stream.\n"
            "You can also use /trigger_build_schedule to manually schedule your next stream\n"
            "If you would like stream to be automatically scheduled after each broadcast, use /set_stream_days to add days to the scheduler\n"
            "then use /set_auto_schedule_nearest and set it to true."
        )
