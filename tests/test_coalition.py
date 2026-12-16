# -*- coding: utf-8 -*-
"""Coalition campaigns: invites and the ally cap, escrowed troops, the
vehicle guard, launch and resolve, and the feature toggle."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import admin_panel
import broadcast
import coalition
from stubs import Call, Chat, Message, StubBot, User, add_group, make_db

OWNER = 100
LORD = 300
ALLY = 301
STRANGER = 400
PERSIA = -1001
ROME = -1002
EGYPT = -1003
SPARTA = -1004


class CoalitionTestCase(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.bot = StubBot(chats={
            OWNER: Chat(OWNER, 'private', first_name='Owner'),
            LORD: Chat(LORD, 'private', first_name='Cyrus'),
            ALLY: Chat(ALLY, 'private', first_name='Marcus'),
            STRANGER: Chat(STRANGER, 'private', first_name='Nobody'),
            PERSIA: Chat(PERSIA, title='Persia'),
            ROME: Chat(ROME, title='Rome'),
            EGYPT: Chat(EGYPT, title='Egypt'),
            SPARTA: Chat(SPARTA, title='Sparta'),
        })
        admin_panel._title_cache.clear()
        admin_panel._name_cache.clear()
        admin_panel.set_lord_guard(None)
        admin_panel.init(self.bot, self.conn, OWNER, '@news', '@war', lang='en')
        broadcast._drafts.clear()
        self.addCleanup(broadcast._drafts.clear)
        broadcast.init(self.bot, self.conn, '@news', '@war', lang='en',
                       is_admin=admin_panel.is_admin,
                       notify_admins=admin_panel.notify_admins,
                       war_photo=admin_panel.war_photo, audit=admin_panel.log,
                       joint_enabled=lambda: admin_panel.feature_enabled('coalition'))
        coalition._drafts.clear()
        self.addCleanup(coalition._drafts.clear)
        coalition._steps.clear()
        self.addCleanup(coalition._steps.clear)
        coalition.init(self.bot, self.conn, '@news', '@war', lang='en',
                       is_admin=admin_panel.is_admin, require_owner=admin_panel.is_owner,
                       require_admin=admin_panel._require_admin,
                       answer=admin_panel._answer, show=admin_panel._show,
                       log=admin_panel.log, next_step=admin_panel._next_step,
                       back_button=admin_panel._back_row, title=admin_panel._title,
                       notify_admins=admin_panel.notify_admins,
                       war_photo=admin_panel.war_photo)
        coalition.set_vehicle_guard(lambda gid, kind: kind in self.blocked.get(gid, ()))
        self.blocked = {}
        add_group(self.conn, LORD, PERSIA, swordsmen=1000, gunmen=500,
                  small_ships=10, caravans=5)
        add_group(self.conn, ALLY, ROME, swordsmen=800)
        add_group(self.conn, 2, EGYPT, swordsmen=600)
        add_group(self.conn, 3, SPARTA, swordsmen=700)

    # --- helpers --------------------------------------------------------
    def tap(self, data, user_id=LORD, chat=PERSIA):
        coalition.handle_callback(
            Call(data, User(user_id), Message(Chat(chat, 'supergroup'), User(user_id))))

    def feed(self, text, user_id=LORD):
        self.bot.next_steps[-1][1](Message(Chat(0), User(user_id), text=text))

    def commit(self, user_id, amounts):
        """Answer every pending unit prompt for a draft."""
        while coalition._drafts.get(user_id, {}).get('queue'):
            key, _maximum = coalition._drafts[user_id]['queue'][0]
            self.feed(str(amounts.get(key, 0)), user_id)

    def campaign_row(self, cid):
        rows = coalition._q("SELECT * FROM coalition_campaigns WHERE campaign_id=?", (cid,))
        return rows[0] if rows else None

    def member_row(self, cid, group_id):
        rows = coalition._q("SELECT * FROM coalition_members WHERE campaign_id=? AND "
                            "group_id=?", (cid, group_id))
        return rows[0] if rows else None

    def held(self, group_id, key):
        rows = coalition._q(f"SELECT {key} AS n FROM users WHERE group_id=?", (group_id,))
        return rows[0]['n']

    def start_campaign(self, user_id=LORD, chat=PERSIA, units=None):
        """Drive the whole leader flow up to a created, open campaign."""
        self.tap('cc:new', user_id, chat)
        self.tap('cc:k:land', user_id, chat)
        for answer in ('joint assault', 'Persia', 'Rome', 'three days'):
            self.feed(answer, user_id)
        self.commit(user_id, units if units is not None else {'swordsmen': 100})
        self.tap('cc:go', user_id, chat)
        rows = coalition._q("SELECT campaign_id FROM coalition_campaigns "
                            "ORDER BY campaign_id DESC LIMIT 1")
        return rows[0]['campaign_id']


# ---------------------------------------------------------------------------
# Opening a coalition
# ---------------------------------------------------------------------------


class OpenTest(CoalitionTestCase):

    def test_a_lord_creates_a_campaign_and_escrows_their_troops(self):
        cid = self.start_campaign(units={'swordsmen': 400, 'gunmen': 100})
        row = self.campaign_row(cid)
        self.assertEqual(row['status'], 'open')
        self.assertEqual(row['kind'], 'land')
        self.assertEqual(row['leader_group'], PERSIA)
        leader = self.member_row(cid, PERSIA)
        self.assertEqual(leader['status'], 'joined')
        self.assertEqual(json.loads(leader['units']),
                         {'swordsmen': 400, 'gunmen': 100})
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 600)
        self.assertEqual(self.held(PERSIA, 'gunmen'), 400)

    def test_the_country_cannot_run_two_coalitions_at_once(self):
        self.start_campaign()
        self.tap('cc:new')
        self.assertIn('already on a coalition', self.bot.last_answer()[1])

    def test_a_non_lord_cannot_start_one(self):
        self.tap('cc:new', STRANGER, Chat(STRANGER, 'private'))
        self.assertIn('not the lord', self.bot.last_answer()[1])

    def test_pledging_more_than_owned_is_refused_without_taking_anything(self):
        self.tap('cc:new')
        self.tap('cc:k:land')
        for answer in ('x', 'a', 'b', 'soon'):
            self.feed(answer)
        self.feed('5000')               # swordsmen are asked first: over the 1000 held
        self.commit(LORD, {})           # the re-ask, then every other unit
        self.tap('cc:go')
        self.assertIn('No troops were chosen', self.bot.last_answer()[1])
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 1000)
        self.assertIsNone(self.campaign_row(1))

    def test_ships_cannot_be_pledged_while_a_sea_trade_is_in_flight(self):
        self.blocked[PERSIA] = ('sea',)
        self.tap('cc:new')
        self.tap('cc:k:sea')
        for answer in ('x', 'a', 'b', 'soon'):
            self.feed(answer)
        self.assertIn('small_ships', [key for key, _ in coalition._drafts[LORD]['queue']])
        self.commit(LORD, {'small_ships': 5})
        self.tap('cc:go')
        self.assertIn('sea trade is in flight', self.bot.last_answer()[1])
        self.assertEqual(self.held(PERSIA, 'small_ships'), 10)


# ---------------------------------------------------------------------------
# Invites
# ---------------------------------------------------------------------------


class InviteTest(CoalitionTestCase):

    def test_an_invite_reaches_the_allys_group_and_is_capped(self):
        cid = self.start_campaign()
        self.tap(f'cc:iv:{cid}:{ROME}')
        invite = [text for chat, text in self.bot.sent if chat == ROME][-1]
        self.assertIn('Persia', invite)
        # the cap is 2: Egypt fills the second seat, a third is refused
        self.tap(f'cc:iv:{cid}:{EGYPT}')
        self.tap(f'cc:iv:{cid}:{SPARTA}')
        self.assertIn('full', self.bot.last_answer()[1])

    def test_only_the_leader_can_invite(self):
        cid = self.start_campaign()
        self.tap(f'cc:iv:{cid}:{EGYPT}', ALLY, ROME)
        self.assertIn("commander", self.bot.last_answer()[1])

    def test_joining_escrows_the_allys_troops(self):
        cid = self.start_campaign()
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.tap(f'cc:join:{cid}', ALLY, ROME)
        self.commit(ALLY, {'swordsmen': 300})
        member = self.member_row(cid, ROME)
        self.assertEqual(member['status'], 'joined')
        self.assertEqual(json.loads(member['units']), {'swordsmen': 300})
        self.assertEqual(self.held(ROME, 'swordsmen'), 500)
        # and the leader hears about it
        notices = [text for chat, text in self.bot.sent if chat == PERSIA]
        self.assertTrue(any('Rome' in text and 'joined' in text for text in notices))

    def test_declining_keeps_the_seat_open(self):
        cid = self.start_campaign()
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.tap(f'cc:dec:{cid}', ALLY, ROME)
        self.assertEqual(self.member_row(cid, ROME)['status'], 'declined')
        self.assertEqual(self.held(ROME, 'swordsmen'), 800)
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.assertEqual(self.member_row(cid, ROME)['status'], 'invited')

    def test_a_stale_invite_is_refused(self):
        cid = self.start_campaign()
        self.tap(f'cc:iv:{cid}:{ROME}')
        coalition._exec("UPDATE coalition_members SET updated_at=? "
                        "WHERE campaign_id=? AND group_id=?",
                        (coalition._now() - 8 * 86400, cid, ROME))
        self.tap(f'cc:join:{cid}', ALLY, ROME)
        self.assertIn('expired', self.bot.last_answer()[1])
        self.assertEqual(self.member_row(cid, ROME)['status'], 'expired')

    def test_a_country_on_another_coalition_cannot_accept(self):
        cid = self.start_campaign()
        other = self.start_campaign(user_id=2, chat=EGYPT)
        self.tap(f'cc:iv:{other}:{ROME}', user_id=2, chat=EGYPT)
        self.tap(f'cc:join:{other}', ALLY, ROME)
        self.commit(ALLY, {'swordsmen': 100})
        # ROME is now on the second campaign; the first invite must be refused
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.assertIn('already on another', self.bot.last_answer()[1])


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------


class LaunchTest(CoalitionTestCase):

    def test_launch_announces_every_commander_on_the_war_channel(self):
        cid = self.start_campaign(units={'swordsmen': 400})
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.tap(f'cc:join:{cid}', ALLY, ROME)
        self.commit(ALLY, {'swordsmen': 200})
        self.tap(f'cc:ln:{cid}')
        self.assertEqual(self.campaign_row(cid)['status'], 'launched')
        war = [text for chat, text in self.bot.sent if chat == '@war'][-1]
        self.assertIn('Persia', war)
        self.assertIn('Rome', war)
        rome_notices = [text for chat, text in self.bot.sent if chat == ROME]
        self.assertTrue(any('set out' in text for text in rome_notices))

    def test_only_the_leader_can_launch(self):
        cid = self.start_campaign()
        self.tap(f'cc:ln:{cid}', ALLY, ROME)
        self.assertIn("commander", self.bot.last_answer()[1])
        self.assertEqual(self.campaign_row(cid)['status'], 'open')


# ---------------------------------------------------------------------------
# Resolution and cancellation
# ---------------------------------------------------------------------------


class ResolveTest(CoalitionTestCase):

    def resolve(self, cid, pcts):
        admin = OWNER
        call = Call(f'ap:colr:{cid}', User(admin), Message(Chat(OWNER, 'private'), User(admin)))
        coalition.handle(call, call.data.split(':'))
        for pct in pcts:
            self.bot.next_steps[-1][1](Message(Chat(0), User(admin), text=str(pct)))

    def test_resolution_returns_the_surviving_fraction_in_one_transaction(self):
        cid = self.start_campaign(units={'swordsmen': 400, 'gunmen': 100})
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.tap(f'cc:join:{cid}', ALLY, ROME)
        self.feed('300', ALLY)
        self.tap(f'cc:ln:{cid}')
        self.resolve(cid, [50, 100])
        self.assertEqual(self.campaign_row(cid)['status'], 'resolved')
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 800)   # 600 + 200 back
        self.assertEqual(self.held(PERSIA, 'gunmen'), 450)      # 400 + 50 back
        self.assertEqual(self.held(ROME, 'swordsmen'), 800)     # all 300 back
        self.assertEqual(self.member_row(cid, PERSIA)['status'], 'returned')

    def test_resolution_is_refused_while_the_campaign_is_still_open(self):
        cid = self.start_campaign()
        self.resolve(cid, [100])
        self.assertEqual(self.campaign_row(cid)['status'], 'open')

    def test_cancelling_before_launch_refunds_everyone(self):
        cid = self.start_campaign(units={'swordsmen': 400})
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.tap(f'cc:join:{cid}', ALLY, ROME)
        self.commit(ALLY, {'swordsmen': 300})
        self.tap(f'cc:cx:{cid}')
        self.assertEqual(self.campaign_row(cid)['status'], 'cancelled')
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 1000)
        self.assertEqual(self.held(ROME, 'swordsmen'), 800)
        self.assertEqual(self.member_row(cid, ROME)['status'], 'returned')

    def test_the_leader_cannot_cancel_after_launch(self):
        cid = self.start_campaign()
        self.tap(f'cc:ln:{cid}')
        self.tap(f'cc:cx:{cid}')
        self.assertIn('admin panel', self.bot.last_answer()[1])
        self.assertEqual(self.campaign_row(cid)['status'], 'launched')


# ---------------------------------------------------------------------------
# The feature toggle and the panel
# ---------------------------------------------------------------------------


class ToggleTest(CoalitionTestCase):

    def test_the_joint_option_follows_the_coalition_toggle(self):
        admin_panel._set_feature('coalition', False)
        broadcast.start_campaign(Message(Chat(PERSIA, 'supergroup'), User(LORD)), LORD)
        buttons = self.bot.last_keyboard()
        self.assertNotIn('cc:new', buttons)
        admin_panel._set_feature('coalition', True)
        broadcast.start_campaign(Message(Chat(PERSIA, 'supergroup'), User(LORD)), LORD)
        self.assertIn('cc:new', self.bot.last_keyboard())

    def test_disabled_feature_blocks_the_callbacks(self):
        admin_panel._set_feature('coalition', False)
        call = Call('cc:new', User(LORD), Message(Chat(PERSIA, 'supergroup'), User(LORD)))
        self.assertFalse(admin_panel.require_feature(call, 'coalition'))

    def test_the_panel_lists_and_views_campaigns(self):
        cid = self.start_campaign()
        call = Call('ap:col', User(OWNER), Message(Chat(OWNER, 'private'), User(OWNER)))
        coalition.handle(call, call.data.split(':'))
        shown = self.bot.edits[-1][2] if self.bot.edits else self.bot.last_sent_text()
        self.assertIn(f'#{cid}', shown)
        call = Call(f'ap:colv:{cid}', User(OWNER),
                    Message(Chat(OWNER, 'private'), User(OWNER)))
        coalition.handle(call, call.data.split(':'))
        shown = self.bot.edits[-1][2] if self.bot.edits else self.bot.last_sent_text()
        self.assertIn('Persia', shown)

    def test_allies_cap_setting_is_stored_and_enforced(self):
        call = Call('ap:colsm', User(OWNER), Message(Chat(OWNER, 'private'), User(OWNER)))
        coalition.handle(call, call.data.split(':'))
        self.bot.next_steps[-1][1](Message(Chat(0), User(OWNER), text='1'))
        self.assertEqual(coalition.max_allies(), 1)
        cid = self.start_campaign()
        self.tap(f'cc:iv:{cid}:{ROME}')
        self.tap(f'cc:iv:{cid}:{EGYPT}')
        self.assertIn('full', self.bot.last_answer()[1])


# ---------------------------------------------------------------------------
# Escrow arithmetic
# ---------------------------------------------------------------------------


class EscrowTest(CoalitionTestCase):

    def test_pledge_takes_nothing_when_one_unit_is_short(self):
        self.assertFalse(coalition._pledge(PERSIA, {'swordsmen': 1000, 'gunmen': 501}))
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 1000)
        self.assertEqual(self.held(PERSIA, 'gunmen'), 500)

    def test_return_credits_the_fraction_back(self):
        coalition._pledge(PERSIA, {'swordsmen': 400})
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 600)
        coalition._return(PERSIA, {'swordsmen': 400}, 0.25)
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 700)

    def test_injection_through_unit_names_is_ignored(self):
        self.assertFalse(coalition._pledge(PERSIA, {'swordsmen; DROP TABLE users': 1}))
        self.assertEqual(self.held(PERSIA, 'swordsmen'), 1000)


if __name__ == '__main__':
    unittest.main()
