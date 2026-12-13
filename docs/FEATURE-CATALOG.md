# Feature catalogue

Status: **Observed** means visible in screenshots; **Pending** means the implementation rules are not yet evidenced.

| Area | Feature | Status | Evidence still needed |
|---|---|---|---|
| Entry | /start and main menu | Observed | Final text and branding |
| Profile | Automatic Telegram identity context | Observed | Full profile screen |
| Registration | Success and already-participated responses | Observed | Uniqueness scope and exact registration rules |
| Giveaway | Create giveaway | Observed | Full wizard steps |
| Giveaway | Public username/private numeric channel ID | Observed | Channel validation and admin-permission checks |
| Giveaway | Cancel creation | Observed | State reset/cancellation details |
| Entries | Public contestant cards | Observed | Exact fields and visibility controls |
| Voting | Channel Vote button | Observed | Bot deep-link and confirmation details |
| Mini App | Open Mini App | Observed | All Mini App screens |
| Events | Event listing | Observed | Filters and event detail behaviour |
| Plans | Plan listing | Observed | Entitlements and billing rules |
| Channels | Channel management | Observed | Add/remove/check/admin flows |
| Features | Feature catalogue | Observed | Access controls |
| Referrals | Refer & Earn / Referral Top | Observed | Attribution and reward rules |
| Rewards | Daily Rewards / Missions / Lucky Spin | Observed | Eligibility, cooldown and abuse rules |
| Promo | Promo Code | Observed | Creation, redemption and limits |
| Wallet | Wallet | Observed | Ledger rules; payments disabled in test starter |
| Support | Request / Support | Observed | Categories and Owner routing |
| Owner | Owner Info | Observed | Public contact fields |
| Premium | Go Premium / Earn Premium Credit | Observed | Plans and entitlements; payments disabled |

## Recommended implementation order

1. Startup, config, logging and numeric Owner authorization.
2. Persistent database schema, migrations and encrypted backup.
3. Registration and profile.
4. Channel linking, permissions and private/public channel resolution.
5. Giveaway wizard, validation and publication.
6. Participant moderation and review queue.
7. Channel Vote button → bot deep link → membership → confirmation → idempotent vote.
8. Campaign closing, rankings, winners and history.
9. Mini App read-only views over Bot-owned data.
10. Premium, referral, promo, rewards and wallet after complete rules are supplied.
