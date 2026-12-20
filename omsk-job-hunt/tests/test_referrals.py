from datetime import datetime, timedelta, timezone

from jobhunt.bot.referrals import REFERRAL_DAYS, invite_link, parse_referrer
from jobhunt.db import DB, UserSettings

# «Сейчас» динамическое: фиксированная дата устарела, и премиум «истёк» на ровном месте.
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def make_db(tmp_path):
    return DB(tmp_path / "t.db")


def test_parse_referrer_reads_ref_deep_link():
    assert parse_referrer("ref_123", user_id=7) == 123


def test_parse_referrer_ignores_self_invite_and_garbage():
    assert parse_referrer("ref_7", user_id=7) is None
    assert parse_referrer("ref_abc", user_id=7) is None
    assert parse_referrer("ref_", user_id=7) is None
    assert parse_referrer("promo", user_id=7) is None
    assert parse_referrer(None, user_id=7) is None


def test_invite_link_points_to_bot_with_user_id():
    assert invite_link("omwork_bot", 42) == "https://t.me/omwork_bot?start=ref_42"


def test_first_contact_fixes_referrer(tmp_path):
    db = make_db(tmp_path)
    assert db.register_contact(10, referred_by=123) is True
    assert db.register_contact(10, referred_by=999) is False
    db.close()
    db = make_db(tmp_path)
    assert db.reward_referrer(10, REFERRAL_DAYS, now=NOW) == (123, NOW + timedelta(days=7))
    db.close()


def test_reward_is_granted_once_per_invitee(tmp_path):
    db = make_db(tmp_path)
    db.register_contact(10, referred_by=123)
    assert db.reward_referrer(10, REFERRAL_DAYS, now=NOW) is not None
    assert db.reward_referrer(10, REFERRAL_DAYS, now=NOW) is None


def test_reward_extends_existing_premium_instead_of_resetting(tmp_path):
    db = make_db(tmp_path)
    db.register_contact(10, referred_by=123)
    db.reward_referrer(10, REFERRAL_DAYS, now=NOW)
    db.register_contact(11, referred_by=123)
    inviter, until = db.reward_referrer(11, REFERRAL_DAYS, now=NOW)
    assert inviter == 123
    assert until == NOW + timedelta(days=14)


def test_no_reward_without_referrer_or_self_referral(tmp_path):
    db = make_db(tmp_path)
    db.register_contact(10)
    assert db.reward_referrer(10, REFERRAL_DAYS, now=NOW) is None
    db.register_contact(11, referred_by=11)
    assert db.reward_referrer(11, REFERRAL_DAYS, now=NOW) is None


def test_expired_referral_premium_is_not_premium(tmp_path):
    db = make_db(tmp_path)
    db.save_user_settings(UserSettings(user_id=123))
    db.register_contact(123)
    db.register_contact(10, referred_by=123)
    db.reward_referrer(10, REFERRAL_DAYS, now=NOW)
    assert db.get_user_settings(123).is_premium is True
    assert db.active_premium_until(123, now=NOW + timedelta(days=8)) is None


def test_referral_premium_makes_user_premium(tmp_path):
    db = make_db(tmp_path)
    db.save_user_settings(UserSettings(user_id=123))
    db.register_contact(10, referred_by=123)
    db.reward_referrer(10, REFERRAL_DAYS)
    assert db.get_user_settings(123).is_premium is True


def test_referral_count_counts_only_rewarded(tmp_path):
    db = make_db(tmp_path)
    db.register_contact(10, referred_by=123)
    db.register_contact(11, referred_by=123)
    db.register_contact(12, referred_by=123)
    assert db.referral_count(123) == 0
    db.reward_referrer(10, REFERRAL_DAYS)
    db.reward_referrer(11, REFERRAL_DAYS)
    assert db.referral_count(123) == 2
