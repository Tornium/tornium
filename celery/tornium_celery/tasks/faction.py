# Copyright (C) 2021-2025 tiksan
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import datetime
import inspect
import math
import random
import re
import time
import typing
import urllib.parse
from decimal import DivisionByZero

from peewee import JOIN, DoesNotExist
from tornium_commons import with_db_connection
from tornium_commons.errors import DiscordError, NetworkingError
from tornium_commons.formatters import (
    LinkHTMLParser,
    bs_to_range,
    commas,
    date_to_timestamp,
    timestamp,
    torn_timestamp,
)
from tornium_commons.models import (
    Faction,
    Item,
    PersonalStats,
    Retaliation,
    Server,
    ServerAttackConfig,
    Stat,
    TornKey,
    User,
    Withdrawal,
)
from tornium_commons.skyutils import SKYNET_ERROR, SKYNET_GOOD

import celery
from celery.utils.log import get_task_logger

from .api import discordpatch, discordpost, tornget
from .misc import send_dm
from .user import update_user

logger = get_task_logger("celery_app")


@celery.shared_task(
    name="tasks.faction.update_faction_ts",
    routing_key="default.update_faction_ts",
    queue="default",
    time_limit=5,
)
@with_db_connection
def update_faction_ts(faction_ts_data):
    # TODO: This needs to be moved to Elixir
    if not faction_ts_data["status"]:
        return

    for user_id, user_data in faction_ts_data["faction"]["members"].items():
        if "spy" not in user_data:
            continue

        try:
            user: User = User.select().where(User.tid == int(user_id)).get()
        except DoesNotExist:
            continue

        if user.key is not None:
            continue
        elif user.battlescore_update is not None and user_data["spy"]["timestamp"] <= timestamp(
            user.battlescore_update
        ):
            continue

        user.battlescore = (
            math.sqrt(user_data["spy"]["strength"])
            + math.sqrt(user_data["spy"]["defense"])
            + math.sqrt(user_data["spy"]["speed"])
            + math.sqrt(user_data["spy"]["dexterity"])
        )
        user.strength = user_data["spy"]["strength"]
        user.defense = user_data["spy"]["defense"]
        user.speed = user_data["spy"]["speed"]
        user.dexterity = user_data["spy"]["dexterity"]
        user.battlescore_update = datetime.datetime.fromtimestamp(
            user_data["spy"]["timestamp"], tz=datetime.timezone.utc
        )
        user.save()


@celery.shared_task(
    name="tasks.faction.fetch_attacks_runner",
    routing_key="default.fetch_attacks_runner",
    queue="default",
    time_limit=15,
)
@with_db_connection
def fetch_attacks_runner():
    now = datetime.datetime.utcnow()
    now_unix = now.timestamp()

    api_key: TornKey
    for api_key in (
        TornKey.select(TornKey, User, Faction)
        .distinct(User.faction)
        .join(User)
        .join(Faction)
        .where(
            (TornKey.default == True)
            & (TornKey.disabled == False)
            & (TornKey.paused == False)
            & (User.faction.is_null(False))
            & (User.faction_aa == True)
        )
    ):
        faction: Faction = api_key.user.faction
        if faction is None:
            continue
        elif faction.last_attacks is None or timestamp(faction.last_attacks) == 0:
            faction.last_attacks = now
            Faction.update(last_attacks=now).where(Faction.tid == faction.tid).execute()

            continue
        elif time.time() - timestamp(faction.last_attacks) > 86401:  # One day
            # Prevents old data from being added (especially for retals)
            faction.last_attacks = now
            Faction.update(last_attacks=now).where(Faction.tid == faction.tid).execute()

            continue

        last_attacks: int = timestamp(faction.last_attacks)

        tornget.signature(
            kwargs={
                "endpoint": f"faction/?selections=basic,attacks&from={last_attacks - 1}&timestamp={now_unix}",
                "key": api_key.api_key,
            },
            queue="api",
        ).apply_async(
            expires=30,
            link=celery.group(
                check_attacks.signature(
                    kwargs={"last_attacks": int(last_attacks)},
                    queue="quick",
                ),
                stat_db_attacks.signature(
                    kwargs={"last_attacks": int(last_attacks)},
                    queue="quick",
                ),
            ),
        )

    retal: Retaliation
    for retal in Retaliation.select().where(
        (Retaliation.attack_ended <= (datetime.datetime.utcnow() - datetime.timedelta(minutes=5)))
        & (Retaliation.channel_id.is_null(False))
        & (Retaliation.message_id.is_null(False))
    ):
        # Runs at 6 minutes after to allow API calls to be made if the attack is made close to timeout
        # TODO: Convert to a delete returning query
        try:
            discordpatch.s(
                f"channels/{retal.channel_id}/messages/{retal.message_id}",
                {
                    "embeds": [
                        {
                            "title": f"Retal Timeout for {retal.defender.faction.name}",
                            "description": (
                                f"{retal.attacker.user_str_self()} of "
                                f"{'N/A' if retal.attacker.faction is None else retal.attacker.faction.name} has attacked "
                                f"{retal.defender.user_str_self()}, but the retaliation timed out "
                                f"<t:{int(timestamp(retal.attack_ended) + 300)}:R>"
                            ),
                            "color": SKYNET_ERROR,
                        }
                    ],
                    "components": [],
                },
            ).apply_async(ignore_result=True)
        except Exception as e:
            logger.exception(e)
            continue

    Retaliation.delete().where(
        Retaliation.attack_ended <= (datetime.datetime.utcnow() - datetime.timedelta(minutes=6))
    ).execute()


@celery.shared_task(
    name="tasks.faction.stat_db_attacks",
    routing_key="quick.stat_db_attacks",
    queue="quick",
    time_limit=5,
)
@with_db_connection
def stat_db_attacks(faction_data: dict, last_attacks: int):
    if len(faction_data.get("attacks", [])) == 0:
        return

    try:
        faction: Faction = Faction.select().where(Faction.tid == faction_data["ID"]).get()
    except (KeyError, DoesNotExist):
        return

    new_last_attacks = last_attacks
    for attack in faction_data["attacks"].values():
        if attack["timestamp_ended"] > new_last_attacks:
            new_last_attacks = attack["timestamp_ended"]

    Faction.update(
        last_attacks=datetime.datetime.fromtimestamp(
            new_last_attacks,
            tz=datetime.timezone.utc,
        )
    ).where(Faction.tid == faction_data["ID"]).execute()

    if not faction.stats_db_enabled:
        return

    attack: dict
    for attack in faction_data["attacks"].values():
        if attack["result"] in [
            "Assist",
            "Lost",
            "Stalemate",
            "Escape",
            "Looted",
            "Interrupted",
            "Timeout",
        ]:
            continue
        elif attack["defender_id"] in [
            4,
            10,
            15,
            17,
            19,
            20,
            21,
        ]:  # Checks if NPC fight (and you defeated NPC)
            continue
        elif attack["modifiers"]["fair_fight"] <= 1.05 or attack["modifiers"]["fair_fight"] == 3:
            # 3x FF can be greater than the defender battlescore indicated. FF of
            # [1, 1.05] can have incorrectly scaled battlescores calculated for the
            # other person.
            continue
        elif attack["timestamp_ended"] <= last_attacks + 1:
            continue

        # User: faction member
        # Opponent: non-faction member regardless of attack or defend

        if attack["defender_faction"] == faction_data["ID"]:  # Defender fac is the fac making the call
            if attack["attacker_id"] in ("", 0):  # Attacker stealthed
                continue
            elif attack["respect"] == 0:  # Attack by fac member
                continue

            user: typing.Optional[User] = (
                User.select(User.battlescore, User.battlescore_update, User.faction)
                .where(User.tid == attack["defender_id"])
                .first()
            )

            if user is None or user.battlescore in (None, 0):
                continue
            elif (
                user.battlescore_update is None or int(time.time()) - timestamp(user.battlescore_update) > 259200
            ):  # Three days
                continue

            opponent_id = attack["attacker_id"]

            if attack["attacker_faction"] != 0:
                Faction.insert(
                    tid=attack["attacker_faction"],
                    name=attack["attacker_factionname"],
                ).on_conflict(
                    conflict_target=[Faction.tid],
                    preserve=[Faction.name],
                ).execute()

            User.insert(
                tid=attack["attacker_id"],
                name=attack["attacker_name"],
                faction=(attack["attacker_faction"] if attack["attacker_faction"] != 0 else None),
            ).on_conflict(
                conflict_target=[User.tid],
                preserve=[User.name, User.faction],
            ).execute()
        else:  # User is the attacker
            user: typing.Optional[User] = (
                User.select(User.battlescore, User.battlescore_update, User.faction)
                .where(User.tid == attack["attacker_id"])
                .first()
            )

            if user is None or user.battlescore in (None, 0):
                continue
            elif (
                user.battlescore_update is None or int(time.time()) - timestamp(user.battlescore_update) > 259200
            ):  # Three days
                continue

            opponent_id = attack["defender_id"]

            if attack["defender_faction"] != 0:
                Faction.insert(
                    tid=attack["defender_faction"],
                    name=attack["defender_factionname"],
                ).on_conflict(
                    conflict_target=[Faction.tid],
                    preserve=[Faction.name],
                ).execute()

            User.insert(
                tid=attack["defender_id"],
                name=attack["defender_name"],
                faction=(attack["defender_faction"] if attack["defender_faction"] != 0 else None),
            ).on_conflict(
                conflict_target=[User.tid],
                preserve=[User.name, User.faction],
            ).execute()

        try:
            update_user.s(tid=opponent_id, key=random.choice(faction.aa_keys)).apply_async(ignore_result=True)
        except IndexError:
            pass

        try:
            if attack["defender_faction"] == faction_data["ID"]:
                opponent_score = user.battlescore / ((attack["modifiers"]["fair_fight"] - 1) * 0.375)
            else:
                opponent_score = (attack["modifiers"]["fair_fight"] - 1) * 0.375 * user.battlescore
        except (DivisionByZero, ZeroDivisionError):
            continue

        if opponent_score == 0:
            continue

        if (
            Stat.select()
            .where(
                (Stat.tid == opponent_id)
                & (
                    Stat.time_added
                    == datetime.datetime.fromtimestamp(attack["timestamp_ended"], tz=datetime.timezone.utc)
                )
                & (Stat.added_group == (0 if faction.stats_db_global else user.faction_id))
            )
            .exists()
        ):
            continue

        try:
            Stat.create(
                tid=opponent_id,
                battlescore=opponent_score,
                time_added=datetime.datetime.fromtimestamp(attack["timestamp_ended"], tz=datetime.timezone.utc),
                added_group=0 if faction.stats_db_global else user.faction_id,
            )
        except Exception as e:
            logger.exception(e)
            continue


def validate_attack_retaliation(attack: dict, faction: Faction) -> bool:
    """
    Validate that the attack is a valid attack that would have completed a retaliation

    Args:
        attack: dict
            Torn attack data
        faction: Faction
            Faction model for the faction this job is running for

    Returns:
        retaliation: bool
            Whether the attack was a valid retaliation
    """

    if attack["result"] != "Hospitalized":
        return False
    elif attack["attacker_faction"] != faction.tid:
        # Attack was not an outgoing attack/defend
        return False
    elif attack["modifiers"]["retaliation"] == 1:
        return False

    return True


def validate_attack_available_retaliation(attack: dict, faction: Faction) -> bool:
    """
    Validate that the attack is a valid attack that can be retaliated for

    Args:
        attack: dict
            Torn attack data
        faction: Faction
            Faction model for the faction this job is running for

    Returns:
        retaliation: bool
            Whether this attack is a valid attack that can be retaliated
    """

    if attack["defender_faction"] != faction.tid:
        # Attack was an outgoing attack
        return False
    elif attack["attacker_id"] in ("", 0):
        # Attacker was stealthed
        return False
    elif attack["respect"] == 0:
        # Attacker was a member of the defender's faction or was a recruit in any faction
        return False
    elif attack["modifiers"]["overseas"] == 1.25 and attack["modifiers"]["war"] == 1:
        # Overseas attack when not in war
        return False
    elif int(time.time()) - attack["timestamp_ended"] >= 300:
        return False
    elif Retaliation.select().where(Retaliation.attack_code == attack["code"]).exists():
        return False

    return True


def generate_retaliation_embed(
    attack: dict,
    faction: Faction,
    attack_config: ServerAttackConfig,
    faction_data: dict,
) -> dict:
    user: User
    try:
        user = (
            User.select(
                User.tid,
                User.name,
                User.battlescore,
                User.battlescore_update,
                User.faction,
            )
            .where(User.tid == attack["defender_id"])
            .get()
        )
    except DoesNotExist:
        user = User.create(
            tid=attack["defender_id"],
            name=attack["defender_name"],
            faction=attack["defender_faction"],
        )

    opponent: User
    try:
        opponent: typing.Optional[User] = (
            User.select(
                User.tid,
                User.name,
            )
            .where(User.tid == attack["attacker_id"])
            .get()
        )
    except DoesNotExist:
        # It is assumed that the attacker is in a faction
        Faction.insert(tid=attack["attacker_faction"], name=attack["attacker_factionname"]).on_conflict_ignore()
        opponent = User.create(
            tid=attack["attacker_id"],
            name=attack["attacker_name"],
            faction=attack["attacker_faction"],
        )

    opponents_personal_stats: typing.Optional[PersonalStats] = (
        PersonalStats.select(
            PersonalStats.xantaken,
            PersonalStats.useractivity,
            PersonalStats.elo,
            PersonalStats.statenhancersused,
            PersonalStats.energydrinkused,
            PersonalStats.booksread,
            PersonalStats.attackswon,
            PersonalStats.respectforfaction,
            PersonalStats.timestamp,
        )
        .where(PersonalStats.user == attack["attacker_id"])
        .first()
    )

    if attack["attacker_faction"] == 0:
        title = f"{faction.name} can retal on {opponent.name} [{opponent.tid}]"
    else:
        title = (
            f"{faction.name} can retal on {opponent.name} [{opponent.tid}] from "
            f"{attack['attacker_factionname']} [{attack['attacker_faction']}]"
        )

    fields = [
        {
            "name": "Timeout",
            "value": f"<t:{attack['timestamp_ended'] + 300}:R>",  # Five minutes after attack ends
        }
    ]

    stat_score = None
    stat_score_update: typing.Optional[int] = None
    now = int(time.time())

    if (
        attack["modifiers"]["fair_fight"] not in (1, 3)
        and user is not None
        and user.battlescore not in (0, None)
        and user.battlescore_update is not None
        and now - timestamp(user.battlescore_update) <= 259200
    ):
        try:
            stat_score = user.battlescore / ((attack["modifiers"]["fair_fight"] - 1) * 0.375)
            stat_score_update = now
        except (DivisionByZero, ZeroDivisionError):
            stat_score = None
            stat_score_update = None

        if stat_score == 0:
            stat_score = None
            stat_score_update = None
    if stat_score is None and stat_score_update is None:
        stat: typing.Optional[Stat]
        if user is not None and user.faction_id is not None:
            stat = (
                Stat.select()
                .where((Stat.tid == opponent.tid) & ((Stat.added_group == 0) | (Stat.added_group == user.faction_id)))
                .order_by(Stat.time_added.desc())
                .first()
            )
        else:
            stat = (
                Stat.select()
                .where((Stat.tid == opponent.tid) & (Stat.added_group == 0))
                .order_by(Stat.time_added.desc())
                .first()
            )

        if stat is not None:
            stat_score = stat.battlescore
            stat_score_update = int(timestamp(stat.time_added))

    if stat_score is not None and stat_score_update is not None:
        minimum, maximum = bs_to_range(stat_score)
        fields.extend(
            (
                {
                    "name": "Estimated Stat Range",
                    "value": f"{commas(round(minimum))} -- {commas(round(maximum))}",
                    "inline": True,
                },
                {
                    "name": "Stat Range Update",
                    "value": f"<t:{stat_score_update}:R>",
                    "inline": True,
                },
            )
        )

    if attack["attacker_faction"] not in (0, ""):
        fields.append(
            {
                "name": "Opponent Faction Chaining",
                "value": f"{attack['chain'] > 10} ({commas(attack['chain'])})",
                "inline": False,
            }
        )

    if attack["modifiers"]["retaliation"] != 1:
        fields.append(
            {
                "name": "Is Retaliation",
                "value": "True",
                "inline": False,
            }
        )

    if attack["modifiers"]["overseas"] != 1:
        fields.append(
            {
                "name": "Overseas Hit",
                "value": f"True ({faction_data['members'][str(attack['defender_id'])]['status']['description'][3:]})",
                "inline": False,
            }
        )

    if (
        opponents_personal_stats is not None
        and int(time.time()) - date_to_timestamp(opponents_personal_stats.timestamp) <= 604800
    ):  # One week
        fields.append(
            {
                "name": "Personal Stats",
                "value": inspect.cleandoc(f"""Xanax Used: {commas(opponents_personal_stats.xantaken)}
                    SEs Used: {commas(opponents_personal_stats.statenhancersused)}
                    E-Cans Used: {commas(opponents_personal_stats.energydrinkused)}
                    Books Read: {commas(opponents_personal_stats.booksread)}

                    ELO: {commas(opponents_personal_stats.elo)}
                    Average Respect: {commas(opponents_personal_stats.respectforfaction / opponents_personal_stats.attackswon, stock_price=True)}
                    """),
            }
        )

    payload = {
        "embeds": [
            {
                "title": title,
                "description": f"{opponent.name} [{opponent.tid}] {attack['result'].lower()} {user.name} "
                f"[{user.tid}] (-{attack['respect_loss']})",
                "fields": fields,
                "timestamp": datetime.datetime.utcnow().isoformat(),
                "footer": {"text": torn_timestamp(attack["timestamp_ended"])},
            }
        ],
        "components": [
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 5,
                        "label": "Attack Log",
                        "url": f"https://www.torn.com/page.php?sid=attackLog&ID={attack['code']}",
                    },
                    {
                        "type": 2,
                        "style": 5,
                        "label": "RETAL!!",
                        "url": f"https://www.torn.com/page.php?sid=attack&user2ID={opponent.tid}",
                    },
                ],
            },
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 5,
                        "label": f"{opponent.name}",
                        "url": f"https://www.torn.com/profiles.php?XID={opponent.tid}",
                    },
                    {
                        "type": 2,
                        "style": 5,
                        "label": f"{attack['attacker_factionname']}",
                        "url": f"https://www.torn.com/factions.php?step=profile&userID={opponent.tid}",
                    },
                ],
            },
        ],
    }

    for role in attack_config.retal_roles:
        if "content" not in payload:
            payload["content"] = ""

        payload["content"] += f"<@&{role}>"

    return payload


# As Torn is removing the incoming chain length from the API, we need to use the respect to
# determine the chain length. The dict shows the chain respect to the chain length for
# chain bonuses. We are skipping the first few chain lengths as they are trivial and will spam
# pings.
CHAIN_BONUS_RESPECT = {
    80: 100,
    160: 250,
    320: 500,
    640: 1_000,
    1280: 2_500,
    2560: 5_000,
    5120: 10_000,
    10240: 25_000,
    20480: 50_000,
    40960: 100_000,
}


def validate_attack_bonus(attack: dict, faction: Faction, attack_config: ServerAttackConfig) -> typing.Optional[int]:
    attack_chain_length: typing.Optional[int] = CHAIN_BONUS_RESPECT.get(attack["respect"])

    if attack["attacker_faction"] == faction.tid:
        return None
    elif attack_chain_length is None:
        # As the attack's respect wasn't in this dict, the attack was not a bonus hit.
        return None
    elif attack_config.chain_bonus_length is None:
        return None
    elif attack_chain_length < attack_config.chain_bonus_length:
        return None

    return attack_chain_length


@celery.shared_task(
    name="tasks.faction.check_attacks",
    routing_key="quick.check_attacks",
    queue="quick",
    time_limit=10,
)
@with_db_connection
def check_attacks(faction_data: dict, last_attacks: int):
    if len(faction_data.get("attacks", [])) == 0:
        return

    try:
        # TODO: Limit selected fields
        faction: Faction = Faction.select().join(Server).where(Faction.tid == faction_data["ID"]).get()
    except (KeyError, DoesNotExist):
        return

    if faction.guild is None:
        return
    elif faction.tid not in faction.guild.factions:
        return

    try:
        attack_config: ServerAttackConfig = (
            ServerAttackConfig.select(
                ServerAttackConfig.retal_roles,
                ServerAttackConfig.retal_channel,
                ServerAttackConfig.retal_wars,
                ServerAttackConfig.chain_bonus_channel,
                ServerAttackConfig.chain_bonus_roles,
                ServerAttackConfig.chain_bonus_length,
                ServerAttackConfig.chain_alert_channel,
                ServerAttackConfig.chain_alert_roles,
                ServerAttackConfig.chain_alert_minimum,
            )
            .where((ServerAttackConfig.server == faction.guild_id) & (ServerAttackConfig.faction == faction.tid))
            .get()
        )
    except DoesNotExist:
        ALERT_RETALS = False
        ALERT_CHAIN_BONUS = False
        ALERT_CHAIN_ALERT = False
    else:
        ALERT_RETALS = attack_config.retal_channel not in (None, 0)
        ALERT_CHAIN_BONUS = attack_config.chain_bonus_channel not in (None, 0)
        ALERT_CHAIN_ALERT = attack_config.chain_alert_channel not in (None, 0)

    latest_outgoing_attack: typing.Optional[typing.Tuple[int, int]] = None

    for attack in faction_data["attacks"].values():
        if attack["result"] in [
            "Assist",
            "Lost",
            "Stalemate",
            "Escape",
            "Looted",
            "Interrupted",
            "Timeout",
        ]:
            continue
        elif attack["defender_id"] in [
            4,
            10,
            15,
            17,
            19,
            20,
            21,
        ]:  # Checks if NPC fight (and you defeated NPC)
            continue

        if attack["attacker_faction"] == faction.tid and (
            latest_outgoing_attack is None or latest_outgoing_attack[0] < attack["timestamp_ended"]
        ):
            # Used to determine the last successful outgoing attack by the faction
            latest_outgoing_attack = (attack["timestamp_ended"], attack["chain"])

        if attack["timestamp_ended"] <= last_attacks + 1:
            continue

        if ALERT_RETALS and validate_attack_retaliation(attack, faction):
            # Retaliation rows are inserted as soon as the original attack is seen, so a retal in the same API
            # response as the original attack is handled as long as the original attack is iterated first. Rows
            # are deleted even if the Discord message ID has not been stored yet so that the retal is not later
            # reported as timed out.

            retal: Retaliation
            for retal in (
                Retaliation.delete()
                .where(
                    (Retaliation.attacker == attack["defender_id"])
                    & (Retaliation.defender << (User.select().where(User.faction == attack["attacker_faction"])))
                )
                .returning(Retaliation.channel_id, Retaliation.message_id)
            ):
                if retal.channel_id is None or retal.message_id is None:
                    continue

                discordpatch.s(
                    f"channels/{retal.channel_id}/messages/{retal.message_id}",
                    {
                        "embeds": [
                            {
                                "title": f"Retal Completed for {faction.name}",
                                "description": (
                                    f"{attack['attacker_name']} [{attack['attacker_id']}] hospitalized {attack['defender_name']} [{attack['defender_id']}] (+{attack['respect_gain']})."
                                ),
                                "color": SKYNET_GOOD,
                            }
                        ],
                        "components": [],
                    },
                ).apply_async(ignore_result=True)
        elif (
            ALERT_RETALS
            and validate_attack_available_retaliation(attack, faction)
            and (attack_config.retal_wars or attack["modifiers"]["war"] == 1)
        ):
            try:
                # Generating the embed also creates the attacker and defender `User` rows if they don't exist yet,
                # so this needs to happen before the `Retaliation` row is inserted.
                payload = generate_retaliation_embed(attack, faction, attack_config, faction_data)
            except Exception as e:
                logger.exception(e)
                insert_retaliation(attack)
                continue

            if not insert_retaliation(attack):
                # Either the retal was already recorded by an overlapping run of this task (and that run is
                # responsible for the Discord message) or the row couldn't be inserted.
                continue

            try:
                discordpost.signature(
                    kwargs={
                        "endpoint": f"channels/{attack_config.retal_channel}/messages",
                        "payload": payload,
                    },
                    queue="api",
                ).apply_async(
                    ignore_result=True,
                    link=store_retaliation_message.signature(
                        kwargs={"attack_code": attack["code"]},
                        queue="quick",
                    ),
                )
            except Exception as e:
                logger.exception(e)
        elif validate_attack_available_retaliation(attack, faction):
            insert_retaliation(attack)

        # Check for bonuses dropped upon this faction
        bonus_length = validate_attack_bonus(attack, faction, attack_config) if ALERT_CHAIN_BONUS else None
        if bonus_length is not None:
            if attack["attacker_id"] in (0, ""):
                attacker_str = "an unknown attacker and faction"
            else:
                attacker_str = f"{attack['attacker_factionname']} [{attack['attacker_faction']}] (through {attack['attacker_name']} [{attack['attacker_id']}])"

            payload = {
                "embeds": [
                    {
                        "title": f"Bonus Dropped Upon {faction.name} [{faction.tid}]",
                        "description": f"A {commas(bonus_length)} bonus hit was dropped upon {faction.name} [{faction.tid}] by {attacker_str} causing a loss of {commas(attack['respect_loss'])} respect.",
                        "color": SKYNET_ERROR,
                    }
                ],
                "components": [
                    {
                        "type": 1,
                        "components": [
                            {
                                "type": 2,
                                "style": 5,
                                "label": "Attack Log",
                                "url": f"https://www.torn.com/page.php?sid=attackLog&ID={attack['code']}",
                            },
                        ],
                    }
                ],
            }

            if attack["attacker_id"] not in (0, ""):
                payload["components"][0]["components"].append(
                    {
                        "type": 2,
                        "style": 5,
                        "label": "Attacking Faction",
                        "url": f"https://www.torn.com/factions.php?step=profile&ID={attack['attacker_faction']}",
                    }
                )

            for role in attack_config.chain_bonus_roles:
                if "content" not in payload:
                    payload["content"] = ""

                payload["content"] += f"<@&{role}>"

            discordpost.s(
                f"channels/{attack_config.chain_bonus_channel}/messages",
                payload=payload,
            ).apply_async(ignore_result=True)

    if (
        latest_outgoing_attack is not None
        and ALERT_CHAIN_ALERT
        and int(time.time()) - latest_outgoing_attack[0] >= 300 - attack_config.chain_alert_minimum
        and int(time.time()) - latest_outgoing_attack[0] < 300
        and latest_outgoing_attack[1] >= 100
    ):
        payload = {
            "content": "Chain alert!! ",
            "embeds": [
                {
                    "title": "Chain Timer Alert",
                    "description": f"The chain timer for {faction.name} [{faction.tid}] has dropped below one minute and will reach zero <t:{latest_outgoing_attack[0] + 300}:R> with a current chain length of {commas(latest_outgoing_attack[1])}.",
                    "color": SKYNET_ERROR,
                }
            ],
            "components": [],
        }

        for role in attack_config.chain_alert_roles:
            if "content" not in payload:
                payload["content"] = ""

            payload["content"] += f"<@&{role}>"

        discordpost.s(f"channels/{attack_config.chain_alert_channel}/messages", payload=payload).apply_async(
            ignore_result=True
        )


def insert_retaliation(attack: dict) -> bool:
    # Insert the `Retaliation` row for an attack that can be retaliated for. The Discord channel and message IDs are
    # filled in later by `store_retaliation_message` once the alert has been sent.
    # Returns a boolean for whether a new row was inserted (False if the row already existed or the insert failed).

    try:
        inserted = list(
            Retaliation.insert(
                attack_code=attack["code"],
                attack_ended=datetime.datetime.fromtimestamp(attack["timestamp_ended"], tz=datetime.timezone.utc),
                defender=attack["defender_id"],
                attacker=attack["attacker_id"],
                message_id=None,
                channel_id=None,
            )
            .on_conflict_ignore()
            .returning(Retaliation.attack_code)
            .execute()
        )
    except Exception as e:
        logger.exception(e)
        return False

    return len(inserted) != 0


@celery.shared_task(
    name="tasks.faction.store_retaliation_message",
    routing_key="quick.store_retaliation_message",
    queue="quick",
    time_limit=5,
)
@with_db_connection
def store_retaliation_message(message: typing.Optional[dict], attack_code: str):
    """
    Callback for `discordpost` for retaliation alerts to store the ID of the Discord message so that the message can
    be edited once the retal is completed or times out.

    If the `Retaliation` row was already deleted (e.g. the retal was completed before this callback ran), this is
    a no-op.
    """

    if not isinstance(message, dict) or message.get("id") is None or message.get("channel_id") is None:
        return

    Retaliation.update(
        message_id=int(message["id"]),
        channel_id=int(message["channel_id"]),
    ).where(Retaliation.attack_code == attack_code).execute()


@celery.shared_task(
    name="tasks.faction.auto_cancel_requests",
    routing_key="default.auto_cancel_requests",
    queue="default",
    time_limit=5,
)
@with_db_connection
def auto_cancel_requests():
    faction_withdrawals: typing.Dict[int, typing.List[int]] = {}

    withdrawal: Withdrawal
    for withdrawal in Withdrawal.select().where(
        (Withdrawal.status == 1)
        & (Withdrawal.time_fulfilled >= datetime.datetime.utcnow() - datetime.timedelta(minutes=11))
        & (Withdrawal.time_fulfilled <= datetime.datetime.utcnow() - datetime.timedelta(minutes=1))
    ):
        # Fulfilled requests that were fulfilled between 1 and 11 minutes before now
        faction_withdrawals.setdefault(withdrawal.faction_id, []).append(withdrawal.wid)

    for faction_id, withdrawals in faction_withdrawals.items():
        try:
            faction: Faction = Faction.select().where(Faction.tid == faction_id).get()
        except DoesNotExist:
            continue

        if len(faction.aa_keys) == 0:
            continue

        tornget.signature(
            kwargs={
                "endpoint": "faction/?selections=fundsnews,basic",
                "key": random.choice(faction.aa_keys),
                "pass_error": True,
            },
            queue="api",
        ).apply_async(
            expires=300,
            link=verify_faction_withdrawals.signature(kwargs={"withdrawals": withdrawals}),
        )

    withdrawal: Withdrawal
    for withdrawal in Withdrawal.select().where(
        (Withdrawal.status == 0)
        & (Withdrawal.expires_at.is_null(False))
        & (Withdrawal.expires_at <= datetime.datetime.utcnow())
    ):  # One hour before now
        Withdrawal.update(status=3, time_fulfilled=datetime.datetime.utcnow()).where(
            Withdrawal.wid == withdrawal.wid
        ).execute()

        if withdrawal.requester is None or withdrawal.requester.discord_id in (0, None):
            continue

        try:
            faction: Faction = (
                Faction.select(Faction.tid, Faction.guild)
                .join(Server, JOIN.LEFT_OUTER)
                .where(Faction.tid == withdrawal.faction_id)
                .first()
            )
        except DoesNotExist:
            continue

        try:
            if faction.guild is not None and str(faction.tid) in faction.guild.banking_config:
                discordpatch.delay(
                    f"channels/{faction.guild.banking_config[str(faction.tid)]['channel']}/messages/{withdrawal.withdrawal_message}",
                    {
                        "embeds": [
                            {
                                "title": f"Vault Request #{withdrawal.wid}",
                                "description": "This request has timed-out and been automatically cancelled by the "
                                "system.",
                                "fields": [
                                    {
                                        "name": "Original Request Amount",
                                        "value": f"{commas(withdrawal.amount)} {'Cash' if withdrawal.cash_request else 'Points'}",
                                    },
                                    {
                                        "name": "Original Requester",
                                        "value": withdrawal.requester.user_str_self(),
                                    },
                                ],
                                "timestamp": datetime.datetime.utcnow().isoformat(),
                                "color": SKYNET_ERROR,
                            }
                        ],
                        "components": [],
                    },
                )
        except Exception as e:
            logger.exception(e)

        try:
            dm_channel = discordpost("users/@me/channels", payload={"recipient_id": withdrawal.requester.discord_id})
        except (DiscordError, NetworkingError):
            continue
        except Exception as e:
            logger.exception(e)
            continue

        discordpost.s(
            f"channels/{dm_channel['id']}/messages",
            payload={
                "embeds": [
                    {
                        "title": "Vault Request Cancelled",
                        "description": f"Your vault request #{withdrawal.wid} has timed-out and has been automatically "
                        f"cancelled. Vault requests will be automatically cancelled after about an hour. If "
                        f"you still require this, please submit a new request.",
                        "timestamp": datetime.datetime.utcnow().isoformat(),
                        "color": SKYNET_ERROR,
                    }
                ]
            },
        ).apply_async(ignore_result=True)


@celery.shared_task(
    name="tasks.faction.verify_faction_withdrawals",
    routing_key="quick.verify_faction_withdrawals",
    queue="quick",
    time_limit=15,
)
@with_db_connection
def verify_faction_withdrawals(funds_news: dict, withdrawals):
    faction_tid = funds_news["ID"]
    missing_fulfillments: typing.List[Withdrawal] = [
        w for w in Withdrawal.select().where(Withdrawal.wid << list(withdrawals)) if w is not None
    ]

    if "error" in funds_news:
        withdrawal: Withdrawal
        for withdrawal in missing_fulfillments:
            requester_discord_id = withdrawal.requester.discord_id
            if requester_discord_id in (None, 0):
                continue

            send_dm(
                requester_discord_id,
                payload={
                    "embeds": [
                        {
                            "title": "Vault Request Unknown Status",
                            "description": (
                                f"Your vault request #{withdrawal.wid} may not have been fulfilled after being marked as fulfilled by "
                                f"{'Someone' if withdrawal.fulfiller == -1 else User.user_str(withdrawal.fulfiller)} due to an "
                                f"error with the Torn API. If you didn't receive the {'money' if withdrawal.cash_request else 'points'}, "
                                f"please redo the vault request for {'$' + commas(withdrawal.amount) if withdrawal.cash_request else commas(withdrawal.amount) + ' points'}."
                            ),
                            "timestamp": datetime.datetime.utcnow().isoformat(),
                            "color": SKYNET_ERROR,
                        }
                    ]
                },
            )
        return

    for fund_action in funds_news.get("fundsnews", {}).values():
        if "was given" not in fund_action["news"]:
            continue

        money_sent = "$" in fund_action["news"]
        requester_html, fulfiller_html = re.findall(r"(<a.+?</a>)", fund_action["news"])

        requester_parser = LinkHTMLParser()
        fulfiller_parser = LinkHTMLParser()
        requester_parser.feed(requester_html)
        fulfiller_parser.feed(fulfiller_html)

        try:
            requester = int(urllib.parse.parse_qs(urllib.parse.urlparse(requester_parser.href).query).get("XID")[0])
            fulfiller = int(urllib.parse.parse_qs(urllib.parse.urlparse(fulfiller_parser.href).query).get("XID")[0])
        except (IndexError, TypeError):
            continue

        value = re.search(
            (r"</a> was given \$(.+?) by <a" if money_sent else r"</a> was given (.+?) points by <a"),
            fund_action["news"],
        ).groups()

        try:
            value = int("".join(value[0].split(",")))
        except (TypeError, ValueError, IndexError):
            continue

        withdrawal: Withdrawal
        for withdrawal in missing_fulfillments:
            update_kwargs = {}

            if withdrawal.requester_id != requester:
                continue
            elif withdrawal.cash_request != money_sent:
                continue
            elif withdrawal.amount != value:
                continue
            elif withdrawal.time_requested.replace(tzinfo=datetime.timezone.utc) >= datetime.datetime.fromtimestamp(
                fund_action["timestamp"], tz=datetime.timezone.utc
            ):
                continue
            elif withdrawal.fulfiller != fulfiller:
                update_kwargs["fulfiller"] = fulfiller

            update_kwargs["time_fulfilled"] = datetime.datetime.fromtimestamp(
                fund_action["timestamp"], tz=datetime.timezone.utc
            )
            Withdrawal.update(**update_kwargs).where(Withdrawal.wid == withdrawal.wid).execute()

            missing_fulfillments.remove(withdrawal)
            break

    if len(missing_fulfillments) == 0:
        return

    try:
        faction = Faction.select().where(Faction.tid == faction_tid).get()
    except DoesNotExist:
        return

    for withdrawal in missing_fulfillments:
        try:
            if faction.guild is not None and str(faction.tid) in faction.guild.banking_config:
                discordpatch.delay(
                    f"channels/{faction.guild.banking_config[str(faction.tid)]['channel']}/messages/{withdrawal.withdrawal_message}",
                    {
                        "embeds": [
                            {
                                "title": f"Vault Request #{withdrawal.wid}",
                                "description": f"This request has been marked as fulfilled by {'Someone' if withdrawal.fulfiller == -1 else User.user_str(withdrawal.fulfiller)} but no subsequent action could be found in the faction logs.",
                                "fields": [
                                    {
                                        "name": "Original Request Amount",
                                        "value": f"{commas(withdrawal.amount)} {'Cash' if withdrawal.cash_request else 'Points'}",
                                    },
                                    {
                                        "name": "Original Requester",
                                        "value": withdrawal.requester.user_str_self(),
                                    },
                                ],
                                "timestamp": datetime.datetime.utcnow().isoformat(),
                                "color": SKYNET_ERROR,
                            }
                        ],
                        "components": [],
                    },
                )
        except Exception as e:
            logger.exception(e)

        requester_discord_id = withdrawal.requester.discord_id
        if requester_discord_id in (None, 0):
            continue

        send_dm(
            requester_discord_id,
            payload={
                "embeds": [
                    {
                        "title": "Vault Request Not Fulfilled",
                        "description": (
                            f"Your vault request #{withdrawal.wid} may not have been fulfilled after being marked as fulfilled by "
                            f"{'Someone' if withdrawal.fulfiller == -1 else User.user_str(withdrawal.fulfiller)} but no subsequent "
                            f"action could be found in the faction logs. If you didn't receive the "
                            f"{'money' if withdrawal.cash_request else 'points'}, please redo the vault request for "
                            f"{'$' + commas(withdrawal.amount) if withdrawal.cash_request else commas(withdrawal.amount) + ' points'}."
                        ),
                        "timestamp": datetime.datetime.utcnow().isoformat(),
                        "color": SKYNET_ERROR,
                    }
                ]
            },
        )


@celery.shared_task(
    name="tasks.faction.armory_check",
    routing_key="quick.armory_check",
    queue="quick",
    time_limit=5,
)
@with_db_connection
def armory_check():
    for api_key in (
        TornKey.select()
        .distinct(TornKey.user.faction.tid)
        .join(User)
        .join(Faction)
        .where((TornKey.default == True) & (TornKey.user.faction_aa == True))
    ):
        faction: typing.Optional[Faction] = Faction.select().where(Faction.tid == api_key.user.faction_id).first()

        if faction is None:
            continue
        elif len(faction.aa_keys) == 0:
            continue
        try:
            if faction.guild is None:
                continue
        except DoesNotExist:
            continue

        if faction.tid not in faction.guild.factions:
            continue
        elif not faction.guild.armory_enabled:
            continue
        elif str(faction.tid) not in faction.guild.armory_config:
            continue
        elif not faction.guild.armory_config[str(faction.tid)].get("enabled", False):
            continue
        elif faction.guild.armory_config[str(faction.tid)].get("channel", 0) == 0:
            continue
        elif len(faction.guild.armory_config[str(faction.tid)].get("items", {})) == 0:
            continue

        tornget.signature(
            kwargs={
                "endpoint": "faction/?selections=armor,boosters,drugs,medical,temporary,utilities,weapons",
                "key": random.choice(faction.aa_keys),
            },
            queue="api",
        ).apply_async(
            expires=300,
            link=armory_check_subtask.signature(
                kwargs={
                    "faction_id": faction.tid,
                },
                queue="quick",
            ),
        )


@celery.shared_task(
    name="tasks.faction.armory_check_subtask",
    routing_key="quick.armory_check_subtask",
    queue="quick",
    time_limit=5,
)
@with_db_connection
def armory_check_subtask(_armory_data, faction_id: int):
    try:
        faction: Faction = Faction.select().where(Faction.tid == faction_id).get()
    except DoesNotExist:
        return

    if faction.guild is None:
        return
    elif faction.tid not in faction.guild.factions:
        return
    elif not faction.guild.armory_enabled:
        return
    elif str(faction.tid) not in faction.guild.armory_config:
        return

    faction_config = faction.guild.armory_config[str(faction.tid)]

    if not faction_config.get("enabled", False):
        return
    elif faction_config.get("channel", 0) == 0:
        return
    elif len(faction_config.get("items", {})) == 0:
        return

    payload = {
        "content": "".join([f"<@&{role}>" for role in faction_config.get("roles", [])]),
        "embeds": [],
        "components": [
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 5,
                        "label": "Armory",
                        "url": "https://www.torn.com/factions.php?step=your&type=1#/tab=armoury",
                    },
                    {
                        "type": 2,
                        "style": 5,
                        "label": "Item Market",
                        "url": "https://www.torn.com/imarket.php",
                    },
                ],
            },
        ],
    }

    in_stock_items: typing.Set[int] = set()

    for armory_type in _armory_data:
        for armory_item in _armory_data[armory_type]:
            quantity = armory_item.get("available") or armory_item.get("quantity") or 0
            minimum = faction_config["items"].get(str(armory_item["ID"]))

            in_stock_items.add(armory_item["ID"])

            if minimum is None:
                continue
            elif quantity >= minimum:
                continue

            item: typing.Optional[Item] = Item.select(Item.market_value).where(Item.tid == armory_item["ID"]).first()

            suffix = (
                ""
                if item is None or item.market_value <= 0
                else f" (worth about ${commas(item.market_value * (minimum - quantity))})"
            )
            payload["embeds"].append(
                {
                    "title": "Low Armory Stock",
                    "description": f"{faction.name} is currently low on {armory_item['name']} ({commas(quantity)} "
                    f"remaining). {commas(minimum - quantity)}x must be bought to meet the minimum quantity{suffix}.",
                    "color": SKYNET_ERROR,
                    "timestamp": datetime.datetime.utcnow().isoformat(),
                    "footer": {"text": torn_timestamp()},
                }
            )

            if len(payload["embeds"]) == 10:
                discordpost.s(
                    f"channels/{faction_config['channel']}/messages",
                    payload=payload,
                    channel=faction_config["channel"],
                ).apply_async(ignore_result=True)
                payload["embeds"].clear()

    out_of_stock_item: int
    for out_of_stock_item in set(map(int, faction_config["items"])) - in_stock_items:
        minimum = faction_config["items"].get(str(out_of_stock_item))
        item: typing.Optional[Item] = (
            Item.select(Item.market_value, Item.name).where(Item.tid == out_of_stock_item).first()
        )

        if minimum is None:
            continue

        suffix = (
            ""
            if item is None or item.market_value <= 0
            else f" (worth about ${commas(item.market_value * (minimum - quantity))})"
        )

        payload["embeds"].append(
            {
                "title": "Armory Out of Stock",
                "description": f"{faction.name} is currently out of stock of {item.name}. "
                f"{commas(minimum)}x must be bought to meet the minimum quantity{suffix}.",
                "color": SKYNET_ERROR,
                "timestamp": datetime.datetime.utcnow().isoformat(),
                "footer": {"text": torn_timestamp()},
            }
        )

        if len(payload["embeds"]) == 10:
            discordpost.s(
                f"channels/{faction_config['channel']}/messages",
                payload=payload,
                channel=faction_config["channel"],
            ).apply_async(ignore_result=True)
            payload["embeds"].clear()

    if len(payload["embeds"]) != 0:
        discordpost.s(
            f"channels/{faction_config['channel']}/messages",
            payload=payload,
            channel=faction_config["channel"],
        ).apply_async(ignore_result=True)
