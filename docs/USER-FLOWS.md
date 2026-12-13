# Observed user flows

## Participant registration
1. User sends `/start`.
2. Bot obtains the Telegram account from the incoming update.
3. Screenshot shows a registration-success response and a profile-share action.
4. A repeated `/start` shows an already-participated response.
5. Exact uniqueness scope, share payload, destination and edit controls remain unspecified.

## Host creates a giveaway
1. Host selects Giveaways/Create Giveaway.
2. Bot asks for a public channel username or private numeric chat ID.
3. Bot provides a Cancel action.
4. Remaining steps are unknown and must be captured in more screenshots.
5. Do not publish until title, rules, prize, duration, host permissions and channel rights are validated.

## Participant voting
1. A contestant card is published in a channel with a Vote button.
2. Required target design: the button opens the bot with a campaign/entry deep link.
3. Bot validates campaign and entry, applies membership requirements, shows the selected entry and asks for confirmation.
4. Vote is committed exactly once with idempotency protection.
5. Mini App does not submit votes.
6. Single/multi voting semantics are selected by the giveaway host and stored per giveaway.

## Mini App
1. Bot sends an Open Mini App button.
2. Telegram profile is detected automatically inside Telegram; no separate login screen.
3. Backend validates signed launch data silently.
4. App reads authorized profile, campaign and channel information.
5. Detailed screens and actions await additional screenshots.
