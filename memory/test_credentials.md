# Test Credentials

## Owner (seeded, unlimited coins, can grant admin)
- email: owner@ktvroom.com
- password: Owner@123
- role: owner

## Developer Panel (ONLY official owner Gmail aahankhan88998@gmail.com, Google login)
- owner@ktvroom.com is owner role but NOT developer (403 on /api/dev/*) by design.
- For tests: insert a temporary session for the existing aahankhan88998@gmail.com user in `user_sessions` (see /app/auth_testing.md), use cookie `session_token` or `Authorization: Bearer <token>`, then delete the session after testing. Do NOT modify that user.

## Test users
- Create via POST /api/auth/register {email, password, name} (new users get role "user", 500 coins)
- Google login via Emergent-managed Google Auth (no password). See /app/auth_testing.md for creating test sessions in mongo (collection user_sessions, cookie `session_token`).

## Auth endpoints
- POST /api/auth/register, POST /api/auth/login, POST /api/auth/refresh, GET /api/auth/me, POST /api/auth/logout
- POST /api/auth/google/session {session_id}
- Cookies: access_token / refresh_token (JWT email login), session_token (Google login)

## Extra test user
- viptest_z1@test.com / Test@1234 (used for VIP expiry tests)

## Cron
- POST /api/cron/vip with Authorization: Bearer $WEBHOOK_CRON_SECRET (backend/.env)
- checkin_t1@test.com / Test@1234, checkin_t2@test.com / Test@1234 (daily check-in tests, already checked in on 2026-11-08)

## VIP effect test users (password Test@1234)
- vip3_test@test.com (VIP3), vip5_test@test.com (VIP5), vip7_test@test.com (VIP7), vip9_test@test.com (VIP9) — vip set directly in mongo, expires +30 days from 2026-11-28
## Phone OTP
- POST /api/auth/phone {id_token} (Firebase ID token). Use Firebase console "Phone numbers for testing" for a fixed test number/OTP.

- ventry_t1@test.com / Test@1234 (owns ventry1, owner of 'My Test Group', CP partner of grp_t2)
- grp_t2@test.com / Test@1234 (group member, CP partner)

## Login by ID
- Login accepts numeric display ID (e.g. owner 137977) OR email + password. Users set password in Settings > Password (email no longer required).
