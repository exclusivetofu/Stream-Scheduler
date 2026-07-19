## IMPORTS ##
from discord.ext import tasks, commands
import discord

from twitchAPI.object.api import ChannelStreamSchedule, ChannelStreamScheduleSegment
from twitchAPI.chat import Chat, EventData, ChatMessage, ChatSub, ChatCommand
from twitchAPI.oauth import UserAuthenticationStorageHelper
from twitchAPI.type import AuthScope, ChatEvent
from twitchAPI.twitch import Twitch
from twitchAPI.helper import first

from datetime import datetime, timedelta
from zoneinfo import available_timezones
from tzlocal import get_localzone
from pathlib import Path
import requests
import random
import json
import time
import sys
import os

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

    target = tomorrow.replace(
        hour=hour,
        minute=minute,
        second=0,
        microsecond=0
    )

    return int(target.timestamp())

def days_since(time_stamp: int):
    return round((int(time.time()) - time_stamp) / 86400)

def truncate_title(title: str, max_length: int = 50) -> str:
    return (
        title
        if len(title) <= max_length
        else title[:max_length - 3] + "..."
    )

## CONSTANTS ##
AUTH_SCOPE = [AuthScope.CHAT_READ, AuthScope.CHAT_EDIT,
              AuthScope.CHANNEL_EDIT_COMMERCIAL, AuthScope.CHANNEL_MANAGE_SCHEDULE,
              AuthScope.CHANNEL_MANAGE_BROADCAST]

DEFAULT_SCHEDULER_CONFIG ={
    "scheduler":{
        "stream_segments": 3,
        "default_segment_duration": 120,
        "ad_break_length": 120,
        "game_cooldown_days": 3,
        "alerts_channel": None,
        "setup_channel": None,
        "default_stream_time_hour": 12,
        "default_stream_time_minute": 30,
        "timezone_of_broadcasts": str(get_localzone()),
        "run_ads": False,
        "schedule_nearest": False,
        "stream_days":{
            "sunday": {
                "hour": None,
                "minute": None
            },
            "monday": {
                "hour": None,
                "minute": None
            },
            "tuesday": {
                "hour": None,
                "minute": None
            },
            "wednesday": {
                "hour": None,
                "minute": None
            },
            "thursday": {
                "hour": None,
                "minute": None
            },
            "friday": {
                "hour": None,
                "minute": None
            },
            "saturday": {
                "hour": None,
                "minute": None
            }
        }
    }
}

VALID_AD_LENGTHS = [0, 30, 60, 90, 120, 150, 180]

class StreamScheduler(commands.Cog):
    def __init__(self, discord_client: discord.Client):
        self.cache_path = Path("cache")
        self.cache_path.mkdir(exist_ok=True)

        data = Path("data")
        data.mkdir(exist_ok=True)
        
        self.discord_client = discord_client
        self.twitch_client: Twitch = None
        self.chat_instance = None

        self.is_live = False

    def twitch_setup(self):
        print("There is no Twitch data in config file, making new data.\n")
        print("1. Visit dev.twitch.tv and login with your Twitch account")
        print("2. Click Create an Application")
        print("3. Give it a name ( This will not be the name of your application that shows up in chat )")
        print("4. In the OAuth Redirect URLs enter http://localhost:17563 ( Do not click Add )")
        print("5. For Category, choose Chat Bot")
        print("6. For Client Type select Confedential")
        print("7. Click Create and you should be redirected to the Console page")
        print("8. Click Manage on the application that you just created")
        print("9. Copy the Client ID")
        client_id = input("10. Paste the Client ID here: ")
        print("11. Click New Secret ( If you are asked if you are sure you want to do so click OK )")
        print("12. Copy the Client Secret")
        client_secret = input("13. Paste the Client Secret here: ")
        channel_name = input("14. Enter the name of your twitch channel here ( the name that apprears in twitch.tv/yourchannelname ): ")

        channel_name = channel_name.lower().replace(" ", "")
       
        twitch_config = {
            "twitch":{
                "client_id": client_id,
                "client_secret": client_secret,
                "channel_name": channel_name,
                "broadcaster_id": None
            }
        }

        self.config.update(twitch_config)

        save_json("config.json", self.config)
    
    async def twitch_login(self): 
        try:
            self.twitch_client = await Twitch(self.config["twitch"]["client_id"], self.config["twitch"]["client_secret"])
            helper = UserAuthenticationStorageHelper(self.twitch_client, AUTH_SCOPE, storage_path="data/twitch_user_token.json")
            await helper.bind()
        except Exception as e:
            print(f"Error logging into Twitch client. Were the Client ID and Secret entered correctly. E001\n{e}")
            sys.exit(1)

        self.broadcaster = await first(self.twitch_client.get_users(logins=[self.config["twitch"]["channel_name"]]))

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
                game_data = await first(self.twitch_client.get_games(game_ids=[category]))
                image_data = requests.get(game_data.box_art_url.replace("{width}", "300").replace("{height}", "400")).content
                with open(image_path, "wb") as file:
                    file.write(image_data)

            file = discord.File(image_path)
            files.append(file)

        return files

    def make_config_display_embed(self):
        embed = discord.Embed(title="Scheduler Configuration Display")

        embed.add_field(name="Default Stream Time (/set_stream_time)", value=f'{self.config["scheduler"]["default_stream_time_hour"]}:{self.config["scheduler"]["default_stream_time_minute"]}')

        embed.add_field(name="Stream Segments (/set_stream_segments)", value=self.config["scheduler"]["stream_segments"])
        embed.add_field(name="Ad Break Length (/set_ad_break_length)", value=f'{self.config["scheduler"]["ad_break_length"]} seconds')

        embed.add_field(name="Game Cooldown Days (/set_game_cooldown_days)", value=self.config["scheduler"]["game_cooldown_days"], inline=False)
        embed.add_field(name="Timezone of Broadcasts (/set_timezone)", value=self.config["scheduler"]["timezone_of_broadcasts"])

        embed.add_field(name="Stream Announcment Channel (/set_alerts_channel)", value=f'<#{self.config["scheduler"]["alerts_channel"]}>', inline=False)
        embed.add_field(name="Scheduler Channel(/set_bot_channel)", value=f'<#{self.config["scheduler"]["setup_channel"]}>')
        
        embed.set_footer(text="View this at anytime with /display_config")

        return embed

    # Scheduler Functions
    def choose_games(self):
        current_time = int(time.time())
        saved_categories = load_json("saved_categories.json")

        eligible = [
            category
            for category in list(saved_categories.keys())
            if days_since(saved_categories[category]["last_played_on_stream"]) >= self.config["scheduler"]["game_cooldown_days"]
        ]

        games_selection= random.sample(eligible, self.config["scheduler"]["stream_segments"])
        return games_selection

    def make_empty_schedule(self):
        default_stream_plan = {
                "time": None,
                "schedule_position": None,
            }

        segment_to_make = 1

        while segment_to_make <= self.config["scheduler"]["stream_segments"]:
            segment ={
                f"segment{segment_to_make}":{
                    "title": None,
                    "category": None,
                    "duration": None,
                    "segment_id": None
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
            category_id = games[segment-1]
            game_name = saved_categories[category_id]["game_name"]
            title = saved_categories[category_id]["last_title_used"]

            stream_plan[f"segment{segment}"]["title"] = title
            stream_plan[f"segment{segment}"]["category"] = category_id
            stream_plan[f"segment{segment}"]["duration"] = self.config["scheduler"]["default_segment_duration"]

            await self.twitch_client.create_channel_stream_schedule_segment(broadcaster_id=self.broadcaster.id, start_time=stream_datetime,
                                                                      timezone=self.config["scheduler"]["timezone_of_broadcasts"], is_recurring=False,
                                                                      duration=str(self.config["scheduler"]["default_segment_duration"]),
                                                                      category_id = category_id, title=title)

            message += f'Segment {segment}: {game_name} \n'
            message += f"Title of stream: {title}\n"

            stream_datetime += timedelta(minutes=self.config["scheduler"]["default_segment_duration"])
            segment += 1

        stream_datetime = datetime.fromtimestamp(time_stamp)
        twitch_schedule: ChannelStreamSchedule = await self.twitch_client.get_channel_stream_schedule(broadcaster_id=self.broadcaster.id, start_time=stream_datetime)

        print(twitch_schedule.segments)

        segment = 1

        while segment <= self.config["scheduler"]["stream_segments"]:
            stream_plan[f"segment{segment}"]["segment_id"] = twitch_schedule.segments[segment-1].id

            segment += 1

        save_json("stream_plan.json", stream_plan)

        files = await self.get_box_art(games)

        channel = self.discord_client.get_channel(self.config["scheduler"]["setup_channel"])
        await channel.send(content=message, files=files)

    async def set_schedule_position(self, position: int | None = None):
        stream_plan = load_json("stream_plan.json")
        stream_plan["schedule_position"] = position
        saved_categories = load_json("saved_categories.json")
        
        if position is not None:
            if not 1 <= position <= self.config["scheduler"]["stream_segments"]:
                return f'These streams are only {self.config["scheduler"]["stream_segments"]} segments long'

            await self.twitch_client.modify_channel_information(self.broadcaster.id, game_id=stream_plan[f"segment{position}"]["category"],
                                                                title=stream_plan[f"segment{position}"]["title"])

            save_json("stream_plan.json", stream_plan)

            return f'Stream information updated\nTitle: {stream_plan[f"segment{position}"]["title"]} Category:{saved_categories[stream_plan[f"segment{position}"]["category"]]["game_name"]}'
        
        save_json("stream_plan.json", stream_plan)

    async def incremnt_schedule_position(self, ad_length: str | None = None) -> str:
        stream_plan = load_json("stream_plan.json")
        stream_plan["schedule_position"] += 1
        schedule_position = stream_plan["schedule_position"]
        saved_categories = load_json("saved_categories.json")

        if schedule_position > self.config["scheduler"]["stream_segments"]:
            return "You have reached the end of the stream schedule"

        await self.twitch_client.modify_channel_information(self.broadcaster.id, game_id=stream_plan[f"segment{schedule_position}"]["category"],
                                                            title=stream_plan[f"segment{schedule_position}"]["title"])
        
        save_json("stream_plan.json", stream_plan)

        if ad_length:
            if ad_length not in VALID_AD_LENGTHS:
                return "Invalid ad break length. Must be 0, 30, 60, 90, 120, 150, or 180"
            
            if ad_length == 0:
                return "Advancing Schedule and skipping commercial break"

            if self.is_live:
                if self.config["scheduler"]["run_ads"]:
                    await self.twitch_client.start_commercial(self.broadcaster.id, int(ad_length))
                else:
                    return "Bot is not allowed to run ads. Use /set_run_ads in discord to change this"
            else:
                return "Streamer is not live"
        else:
            if self.is_live:
                if self.config["scheduler"]["run_ads"]:
                    await self.twitch_client.start_commercial(self.broadcaster.id, self.config["scheduler"]["ad_break_length"])
                else:
                    return "Bot is not allowed to run ads. Use /set_run_ads in discord to change this"
            else:
                return "Streamer is not live"
        return f'Stream information updated\nTitle: {stream_plan[f"segment{schedule_position}"]["title"]} Category:{saved_categories[stream_plan[f"segment{schedule_position}"]["category"]]["game_name"]}'

    # Twitch Event Callbacks
    async def twitch_ready(self, ready_event: EventData):
        print("### Twitch Client Ready ###")
        await ready_event.chat.join_room(self.config["twitch"]["channel_name"])

    # Twithc Command Callbacks
    async def advence_schedule(self, cmd: ChatCommand):
        if not cmd.user.mod and cmd.user.id != self.broadcaster.id:
            return await cmd.reply("You need to be a mod to use this command")
        
        result = await self.incremnt_schedule_position()

        await cmd.reply(result)

    async def change_scheduler_position(self, cmd: ChatCommand):
        if not cmd.user.mod and cmd.user.id != self.broadcaster.id:
            return await cmd.reply("You need to be a mod to use this command")
        
        if cmd.parameter:
            result = await self.set_schedule_position(int(cmd.parameter))
            
            return await cmd.reply(result)

        await cmd.reply(f'Please enter a segment number to jump to from 1 to {self.config["scheduler"]["stream_segments"]}')

    # Auto complete functions
    async def twitch_category_search_autocomlete (self, ctx: discord.AutocompleteContext):
        if not ctx.value:
            return[]
        
        if len(ctx.value) < 5:
            return []
        
        options = []
        
        async for category in self.twitch_client.search_categories(ctx.value, first=10):
            options.append(
                discord.OptionChoice(
                    name=category.name,
                    value=category.id
                )
            )
            
        return options
    
    async def get_saved_categories(self, ctx: discord.AutocompleteContext):
        game_ids: dict = load_json("saved_categories.json")
        
        return [
            discord.OptionChoice(
            name=data["game_name"],
            value=category_id)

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
                value=segment)

            for segment in stream_plan
            if segment.startswith("segment")
        ]

    # Discord Commands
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
    async def set_alerts_channel(self, ctx: discord.ApplicationContext, channel: discord.TextChannel):
        await ctx.defer()

        self.config["scheduler"]["alerts_channel"] = channel.id
        save_json("config.json", self.config)

        await ctx.respond(f"Set the alerts channel to {channel.name}")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_stream_segments(self, ctx: discord.ApplicationContext, segments: int):
        await ctx.defer()

        self.config["scheduler"]["stream_segments"] = segments
        save_json("config.json", self.config)

        self.make_empty_schedule()

        await ctx.respond(f"Scheduled streams are now {segments} segments long")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_ad_break_length(self, ctx: discord.ApplicationContext, 
                                  length = discord.commands.Option(int, "Length of the ad break", required=True, choices=[30, 60, 90, 120, 150, 180])):
        await ctx.defer()
        
        self.config["scheduler"]["ad_break_length"] = length
        save_json("config.json", self.config)

        await ctx.respond(f"Ad breaks between segments will be {length} seconds long")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_run_ads(self, ctx: discord.ApplicationContext,
                          run_ads = discord.commands.Option(bool, required=True, choices=[True, False])):
        await ctx.defer()

        self.config["scheduler"]["run_ads"] = run_ads
        save_json("config.json", self.config)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_game_cooldown_days(self, ctx: discord.ApplicationContext, days: int):
        await ctx.defer()

        self.config["scheduler"]["game_cooldown_days"] = days
        save_json("config.json", self.config)

        await ctx.respond(f"The scheduler will wait {days} days before a game will be automatically scheduled for a stream")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def save_category(self, ctx: discord.ApplicationContext, 
                            search = discord.commands.Option(str, autocomplete=twitch_category_search_autocomlete_wrapper, required=True)):
        await ctx.defer()

        game_data = await first(self.twitch_client.get_games(game_ids=[search]))

        saved_categories = load_json("saved_categories.json")

        if game_data.name in saved_categories:
            return await ctx.respond(f"{game_data.name} is already saved")
        
        saved_game = {
            f"{game_data.id}":{
                "game_name": game_data.name,
                "last_title_used": f"Let's Play {game_data.name}",
                "last_played_on_stream": 1777622400
            }
        }
        
        saved_categories.update(saved_game)

        save_json("saved_categories.json", saved_categories)

        embed = discord.Embed(title="Saved Game to List")
        embed.add_field(name="Title", value = game_data.name)
        embed.add_field(name="Twitch ID", value = game_data.id, inline=False)
        embed.set_image(url=game_data.box_art_url.replace("{width}", "300").replace("{height}", "400"))
        
        await ctx.respond(embed=embed)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_stream_days(self, ctx: discord.ApplicationContext, 
                              day = discord.commands.Option(str, description="Use of day adds it to stream days, adjust hour and minute to specify the time you stream on that day", 
                                                                 choices=["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]),
                              set_as_default = discord.commands.Option(bool, description="Would you like the time you enter to be the default for the days that you stream?", choices=[True, False]),
                              hour = discord.commands.Option(int, description="The hour that you usually stream in 24 hour format (0 to 23)"), 
                              minute = discord.commands.Option(int, choices=[0, 15, 30, 45])):
        await ctx.defer()

        response = ""

        h = self.config["scheduler"]["default_stream_time_hour"]
        m = self.config["scheduler"]["default_stream_time_minute"]
        
        if hour is not None:
            h = hour
        if minute is not None:
            m = minute

        if day:
            self.config["scheduler"]["stream_days"][day]["hour"] = h
            self.config["scheduler"]["stream_days"][day]["minute"] = m

            return await ctx.respond(f"Scheduled streams for {day} will go live at {h}:{m}")
        
        if set_as_default:
            self.config["scheduler"]["default_stream_time_hour"] = h
            self.config["scheduler"]["default_stream_time_minute"] = m

        save_json("config.json", self.config)

        await ctx.respond(f"Scheduled streams will go live at {h}:{m}")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def set_timezone(self, ctx: discord.ApplicationContext,
                           timezone = discord.commands.Option(str, required=True, description="The Time zone where the broadcasts take place in",
                                                              autocomplete=get_timezones_autocomplete_wrapper)):
        await ctx.defer()
        self.config["scheduler"]["timezone_of_broadcasts"] = timezone
        save_json("config.json", self.config)

        await ctx.respond(f"Timezone of broadcasts has been set to {timezone}")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def display_config(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        embed = self.make_config_display_embed()

        await ctx.respond(embed=embed)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def announce_schedule(self, ctx: discord.ApplicationContext):
        await ctx.defer()

        await ctx.respond("Announcing stream")

        stream_plan = load_json("stream_plan.json")
        saved_categories = load_json("saved_categories.json")

        message = f'@everyone\nHere is the stream plan for <t:{stream_plan["time"]}:F> (in <t:{stream_plan["time"]}:R>):\n\n'
        segment = 1
        games = []

        while segment <= self.config["scheduler"]["stream_segments"]:
            category_id = stream_plan[f"segment{segment}"]["category"]
            game_name = saved_categories[category_id]["game_name"]
            title = saved_categories[category_id]["last_title_used"]

            games.append(category_id)

            message += f'Segment {segment}: {game_name} \n'
            message += f"Title of stream: {title}\n"

            segment += 1
        

        files = await self.get_box_art(games)

        channel = self.discord_client.get_channel(self.config["scheduler"]["alerts_channel"])
        await channel.send(content=message, files=files)

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def trigger_build_schedule(self, ctx: discord.ApplicationContext, date = discord.Option(str, description="YYYY-MM-DD", required=True),
                                     time = discord.Option(str, description="HH:MM", required=True)):
        await ctx.defer()

        try:
            date_time = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M")
        except:
            return await ctx.respond("Failed to schedule stream. Check the date and time you entered please :/")
        
        if date_time <= datetime.now():
            return await ctx.respond("The date entered is in the past, scheduled streams must happen in the future")
        
        await self.build_schedule(int(date_time.timestamp()))

        await ctx.respond("Planning schedule...")

    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def modify_segment(self, ctx: discord.ApplicationContext,
                             segment = discord.commands.Option(str, description="Segment to modify", required=True, autocomplete=get_segments_autocomplete_wrapper),
                             category = discord.commands.Option(str, description="New category of the segment", required=False, autocomplete=saved_categories_autocomplete_wrapper),
                             title = discord.commands.Option(str, description="New title of the segment", required=False, default=None),
                             duration = discord.commands.Option(int, description="Duration of the segment in minutes", required=False, min_value=30, max_value=1380)):
        await ctx.defer()

        stream_plan = load_json("stream_plan.json")
        saved_categories = load_json("saved_categories.json")

        category_id = stream_plan[segment]["category"]

        if category:
            category_id = category
            stream_plan[segment]["category"] = category_id
            stream_plan[segment]["title"] = saved_categories[category_id]["last_title_used"]
            

        if title:
            stream_plan[segment]["title"] = title
            saved_categories[category_id]["last_title_used"] = title

        await self.twitch_client.update_channel_stream_schedule_segment(broadcaster_id=self.broadcaster.id, stream_segment_id=stream_plan[segment]["segment_id"], 
                                                                        title=stream_plan[segment]["title"], category_id=stream_plan[segment]["category"])

        if duration:
            stream_plan[segment]["duration"] = duration

            stream_datetime = datetime.fromtimestamp(stream_plan["time"])

            segment_index = 1

            while segment_index <= self.config["scheduler"]["stream_segments"]:                                                                     
                await self.twitch_client.update_channel_stream_schedule_segment(broadcaster_id=self.broadcaster.id, stream_segment_id=stream_plan[f"segment{segment_index}"]["segment_id"], 
                                                                                duration=str(stream_plan[f"segment{segment_index}"]["duration"]), start_time=stream_datetime)
                
                stream_datetime += timedelta(minutes=stream_plan[f"segment{segment_index}"]["duration"])
                segment_index += 1

        save_json("stream_plan.json", stream_plan)
        save_json("saved_categories.json", saved_categories)
                
        game_data = await first(self.twitch_client.get_games(game_ids=[category_id]))

        embed = discord.Embed(title=f"{segment} Updated")
        embed.add_field(name="Title of Stream", value = stream_plan[segment]["title"])
        embed.add_field(name="Game Name", value = game_data.name, inline=False)
        embed.add_field(name="Duration", value=f"{stream_plan[segment]['duration']} minutes")
        embed.set_image(url=game_data.box_art_url.replace("{width}", "300").replace("{height}", "400"))
        
        await ctx.respond(embed=embed)
    
    @commands.slash_command()
    @discord.default_permissions(administrator=True)
    async def change_stream_time(self, ctx: discord.ApplicationContext, date = discord.Option(str, description="YYYY-MM-DD", required=True),
                                 time = discord.Option(str, description="HH:MM", required=True)):
        await ctx.defer()
        try:
            date_time = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M")
        except:
            return await ctx.respond("Failed to change stream schedule. Check the date and time you entered please :/")
        
        stream_plan = load_json("stream_plan.json")

        stream_plan["time"] = int(date_time.timestamp())

        stream_datetime = datetime.fromtimestamp(stream_plan["time"])

        segment_index = 1

        while segment_index <= self.config["scheduler"]["stream_segments"]:                                                                     
            await self.twitch_client.update_channel_stream_schedule_segment(broadcaster_id=self.broadcaster.id, stream_segment_id=stream_plan[f"segment{segment_index}"]["segment_id"], 
                                                                            duration=str(stream_plan[f"segment{segment_index}"]["duration"]), start_time=stream_datetime)
                
            stream_datetime += timedelta(minutes=stream_plan[f"segment{segment_index}"]["duration"])
            segment_index += 1
        
        await ctx.respond(f"The scheduled stream will go live at\n<t:{int(date_time.timestamp())}:F>")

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

        ensure_json("stream_plan.json")
        stream_plan = load_json("stream_plan.json")

        if not stream_plan:
            self.make_empty_schedule()

            print("### Scheduler ready for setup ###")
            print("In your Discord server, go to the channel you want to setup the bot and where it " \
            "sends suggested stream plans and use /set_bot_channel\n then use /set_alerts_channel")

        ensure_json("saved_categories.json")

        await self.twitch_login()

        self.live_check.start()

    # Background Task Loops
    @tasks.loop(seconds=5)
    async def live_check(self):
        stream_data = await first(self.twitch_client.get_streams(user_id=[self.broadcaster.id]))

        currently_live = stream_data is not None

        if currently_live != self.is_live:
            self.is_live = currently_live

            if currently_live:
                await self.set_schedule_position(1)
            else:
                await self.set_schedule_position(None)