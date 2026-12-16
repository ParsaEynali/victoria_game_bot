# Coalition campaigns — three lords, one campaign

Design doc — 2026-12-16

## Why

A campaign today is a solo act: one lord fills the form, the bot announces it to the war
channel, and nothing is bound to it — no troops move, no record persists. Treaties exist
but are decorative. The wanted feature is a **joint campaign**: the starting lord invites
other lords, each commits troops from their own army, and the announcement names every
commander.

## Scope decisions

| Decision | Choice |
|---|---|
| Who can be invited | **Any lord**, not only treaty partners. An alliance requirement would make treaties load-bearing without adding anything to them; an admin who wants politics can enforce it socially. |
| How many allies | A per-feature setting in the admin panel, default **2**, range 0–5. 0 disables inviting (solo campaigns only) without hiding the feature. |
| Where the invite lands | In the invited lord's own group chat, as an inline message with ✅ Join / ❌ Decline — the treaty confirmation pattern. |
| Invite expiry | A tap on a stale invite (older than the panel's expiry setting, default 7 days) is refused with the same wording the campaign draft expiry already uses. |
| Troop commitment | Each participant commits specific unit types and amounts when joining. The units are **deducted immediately** and returned on resolution — the escrow pattern the trade system already uses for cargo and vehicles. |
| Losses and spoils | No battle simulation. When the campaign is resolved, the admin enters a **survival percentage per participant**; the bot returns that fraction of every pledged unit in one transaction and credits the rest as lost. Spoils are not modelled in this version. |
| Ships and caravans | A country with a sea trade in flight cannot commit ships; a land trade in flight blocks caravans. Same guard family as "cannot retire a country while a trade is in flight". |
| One campaign per country | A country with committed troops in an open or launched coalition can neither start nor join another. |
| Feature flag | A new `coalition` feature toggle in ⚙️ *Enable/disable sections*. When off, the joint-campaign option vanishes from the campaign menu and its callbacks are refused, like every other section. |
| Persistence | Database tables, not memory: committed troops must survive a restart, exactly like in-flight trades. |
| Out of scope | Automatic battle resolution, war declarations between coalitions, and coalition-vs-coalition mechanics. |

## What a campaign becomes

Today a campaign is a draft in `broadcast._drafts` that ends as an announcement. A
coalition campaign is a persistent object with members:

```sql
CREATE TABLE IF NOT EXISTS coalition_campaigns (
    campaign_id  INTEGER PRIMARY KEY,
    leader_group INTEGER NOT NULL,
    kind         TEXT NOT NULL,          -- 'land' | 'sea'
    details      TEXT DEFAULT '',
    origin       TEXT DEFAULT '',
    destination  TEXT DEFAULT '',
    arrival      TEXT DEFAULT '',
    status       TEXT NOT NULL,          -- 'open' | 'launched' | 'resolved' | 'cancelled'
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS coalition_members (
    campaign_id INTEGER NOT NULL,
    group_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    role        TEXT NOT NULL,          -- 'leader' | 'ally'
    units       TEXT NOT NULL,          -- JSON {asset_key: count}
    status      TEXT NOT NULL,          -- 'invited' | 'joined' | 'declined'
                                 -- | 'withdrawn' | 'returned'
    updated_at  TEXT NOT NULL,
    UNIQUE (campaign_id, group_id)
);
```

The leader's own `coalition_members` row holds their commitment, so escrow, losses and
returns treat every participant identically. `units` is JSON because the asset catalog is
data, not code: any unit type the game ships with — archers included — can be committed
without this module knowing its name.

## Architecture

```
coalition.py       new module: tables, invites, escrow, resolution
                   init(conn, bot, strings) like trade_system.init
                   set_active_guard(fn) — injected, not imported
broadcast.py       + 'Join a joint campaign' option on the campaign type menu
                   + hands off to coalition.start() once the type is picked
admin_panel.py     + coalition settings (max allies, invite expiry)
                   + active coalitions screen: view, launch, resolve, cancel
admin_strings.py   + fa/en/tr strings for the new screens
main*.py           + coalition.handle_callback(...) wiring, three entrypoints
```

A new module rather than growing `broadcast.py` for the same reason trade lives apart from
the bots: the escrow and resolution paths are game logic, not message formatting.
`broadcast` keeps what it already owns — the form and the war-channel announcement — and
gains one menu option plus one call into `coalition`.

The trade guard is injected, not imported: `coalition` must not import `trade_system`
mirroring why `admin_panel` receives `active_trade_groups` from outside. `main*.py` wires
`coalition.set_active_guard(trade_system.active_vehicle_kinds)` after both are up.

## Flow

```
start (leader)      campaign menu -> 'joint' -> feature on? -> type (land/sea)
                    -> leader already in an open/launched coalition? refuse
                    -> form: details, origin, destination, arrival
                    -> leader commits units -> campaign row + leader member row
                    -> pick allies -> invite sent to each chosen lord's group

invite (ally)       ✅ tap -> still leader's country? -> not expired? -> already joined?
                    -> no blocking trades for the unit kinds offered
                    -> commit units (escrowed) -> status 'joined'
                    -> war channel: "Parsa and Anatolia march on India"

                    ❌ tap -> status 'declined' -> leader is told, seat stays open
                       until launch, within the max-allies cap

launch (leader)     'launch' button -> at least one ally joined or confirmed solo
                    -> status 'launched' -> war channel announcement naming
                    every commander with their committed strength

resolve (admin)     panel screen -> a survival percentage per participant
                    -> one transaction returns that fraction of every pledge
                    -> status 'resolved' -> every lock released

cancel (leader)     before launch only -> full refund of every commitment
                    -> status 'cancelled' -> allies notified
```

Refusals, each with a message in the participant's own language:

* tap on an expired, resolved, cancelled or already-answered invite
* joining a coalition that is already launched
* committing more of a unit than the country owns
* committing ships or caravans while the matching trade kind is in flight
* a country already inside another open/launched coalition
* resolving a campaign that is not launched

## Admin panel

| Screen | What it does |
|---|---|
| ⚙️ Coalition settings | Max allies (0–5), invite expiry in days. |
| ⚔️ Active coalitions | Every open/launched campaign: members, committed units, age. Launch is the leader's button; the admin screen resolves or cancels (owner-only cancel after launch, since troops are out). |

Both are gated by the `coalition` toggle and re-check the tapper like every panel screen.

## Strings and languages

All player-facing text lives in `coalition.STRINGS` in fa/en/tr, following
`broadcast.STRINGS`; panel text goes through `admin_strings.py`. Nothing is hardcoded in
the flow, so the three entrypoints need no text of their own.

## Tests

Following the existing offline suite (stub bot + in-memory SQLite):

* invite → join → escrow deducted → resolve returns survivors in one transaction
* decline and expiry keep the seat open and refund nothing (nothing was taken)
* cancel before launch refunds everyone; after launch it is refused
* double-join, over-commit, ships-with-sea-trade and second-coalition refusals
* feature toggle off removes the menu option and refuses the callbacks
* max-allies cap: the third invite is refused, the fourth when the cap is raised
* restart persistence: commitments and status survive a fresh `init`
