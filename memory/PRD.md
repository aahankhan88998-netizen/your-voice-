# Your Voice (formerly StarVibe) — Singing / Chat / KTV Voice Rooms (PRD)

## Original problem statement
Room app with 3 modes: 1 Singing room, 2 Chat room, 3 KTV mode (reference screenshots: singing = big center singer + lyrics + score; KTV = Pick panel + seat grid). Chat mode = only seats, no KTV. One host seat that only admin & owner can take.
Follow-ups: Real live voice (FREE WebRTC only — getUserMedia + RTCPeerConnection, WebSocket signaling, NO Agora/paid API); Gmail/Google login + email login; user ID, search & follow; room info; room lock/unlock with 4-digit code; home bottom nav 5 icons (Party Room, Cover Song, Mic, Inbox, Me); Owner panel (make admin, ban ID, VIP, send coin); owner wallet unlimited coins; real mic permission popup on Android; design + animations; 12 seats + 1 host seat; gifts; live chat; host approves seat requests; owner uploads songs + sample songs.

## Architecture
- Backend: FastAPI single `server.py` + `seed_data.py`, MongoDB (motor), Emergent Object Storage (songs, covers, avatars), WebSocket `/api/ws/rooms/{room_id}` for WebRTC signaling + "refresh" push.
- Auth: JWT cookies (email/password, bcrypt, brute-force lockout) + Emergent Google Auth (session_token cookie). Unified `users` with custom `user_id` + 6-digit `display_id`.
- Frontend: React mobile-first (max-w-md), dark starry/gold design, framer-motion. Voice = P2P mesh with perfect negotiation, public Google STUN (no TURN).

## Implemented (2026-06)
- Login (Google + email), Party Rooms list w/ mode tabs, Mic studio (create room w/ mode, record/upload cover), Cover Songs feed (play/like), Inbox + DM, Me (wallet, followers, edit profile+avatar), user profile, search by ID/name + follow.
- Room: 1 host seat (owner/admin/room creator only) + 12 seats, seat apply → host approve/reject, kick, lock seat, mic on/off (real getUserMedia), speaking rings, live chat, enter welcomes, gifts (8 gifts, counts, burst animation, heat/charm), room settings (name, announcement, mode switch, lock with 4-digit PIN), PIN dialog.
- Singing mode: center singer, karaoke LRC lyrics synced, score from mic level; KTV: Pick panel, queue (max 2 per user, seated only), synced accompaniment playback, End/skip.
- Owner panel: make/remove admin (owner only), VIP, ban/unban, send coins (owner only), upload/delete songs. Owner wallet unlimited.
- 3 sample songs (SoundHelix instrumental + original sample lyrics), 3 seeded rooms.
- Tested: backend 19/19, frontend ~95% (iteration_1), minor fixes applied after.

## Updates (2026-06, later iterations)
- Host seat bottom-right under 8 seats (9 seats total), room info sheet (DP, name, theme, block/mute lists, share room to inbox), room admins, mute/block, seat invites, room music broadcast (WebRTC), store (frames/entry/theme/card), event banners, notifications, cover comments/drafts, recharge requests, gender/city, profile bg, families (owner/co-captain approve), DM image/voice/1:1 WebRTC call, Sing-a-Track karaoke with LRC + effects, real multiplayer Ludo, profile card popup.
- Developer Panel (/developer, ONLY official owner Gmail in OWNER_EMAILS): VIP 1-9 (badge/frame/entry/card/price), Wealth levels (required gifting coins + upgrade reward), Chance levels (charm), new-user welcome coins (5000 default, once), welcome frame/entry, automatic welcome DM from official owner. Stored in db.app_settings key=global.
- Room chat resets per visit (entered_at); seat gift points per room session reset on leave.
- Tests: iteration_3 — backend 62/62 after fix, frontend flows pass.

## Backlog
- P1: TURN server for strict NAT/mobile networks (WebRTC mesh may fail on some carriers); SFU for big rooms
- P1: Push notifications, VIP frames/entry effects, levels rewards
- P2: Coin recharge (payments), leaderboards, room admins per room, report user, cover comments

## Iteration 4 (2026-06) — StarMaker-style Singing System (Mic tab)
- Songs: owner/admin upload karaoke track + LRC (file or text) + language + cover from Owner Panel Songs tab AND Developer Panel (dev-songs-section). GET /api/songs returns language. GET /api/songs/{id}/audio proxies track bytes (same-origin decode).
- Mic tab: search by title/singer/language + language chips; Studio: headphone reminder (remember choice), real AudioWorklet mic capture sample-aligned with AudioBuffer music, scrolling LRC lyrics with gold progress fill + countdown, pause/resume (ctx suspend), restart, finish, music volume, ear monitor (headphones only), mic level meter.
- Review: real mixed playback (music + voice), play/pause/seek/restart, separate music & voice volume, voice sync ±300ms (auto latency compensation), 6 effects, re-record; save = OfflineAudioContext mix -> MP3 (lamejs) -> upload as Public or Private cover.
- /drafts = My Recordings (all mine, Public/Private toggle, replay, delete). Robust LRC parser (multi-stamps, metadata, offset).
- Tests: iteration_4 backend 13/13 + 48/48 regression, frontend 100%.

## Iteration 5 (2026-06) — Duet, Leaderboards, VIP expiry, room reset
- Duet (StarMaker style, async): Part A records -> posts open duet (mix + voice stem in object storage); anyone joins (/mic?duet=id or Open Duets tab), hears music + partner voice, sings Part B -> duet cover with partner. Parts from LRC A:/B:/AB: prefixes, else alternate lines.
- Leaderboards: GET /api/leaderboard (wealth=coins sent, charm=received; daily/weekly IST from gift_logs, all-time from users.exp/charm). Home strip + /leaderboard page with badges.
- VIP 30 days: vip_expires_at; buy/renew adds 30 days (carry-over); existing VIPs got 30 days at migration; hourly platform cron .emergent/crons.yml -> POST /api/cron/vip (WEBHOOK_CRON_SECRET) sends 3-day/1-day DM reminders and removes expired VIP + vip-equipped items. Store shows days left + Renew (with confirm).
- Room reset: every enter resets that user's chat view; seat gift points reset whenever a user gets seated/unseated (set_seats diff).
- Tests: iteration_5 backend 17/17 + regression 75/75, frontend 100%.

## Iteration 6 (2026-11) — Real Ludo, StarMaker Me/Inbox, Lucky gifts, Combo, Owner VIP/Uploader
- Ludo: tokens hop square-by-square (useAnimate), dice tumble + rattle (last_roll.n), captured token runs back (last_move), movable glow/ping, WebAudio sounds (lib/ludoSound.js).
- Me page light StarMaker style: banner, stats (likes/follow/followers/visitors), VIP banner, tiles, level cards (VIP/Charm/Active/Wealth w/ need-to-level), icon grid. active_exp from room minutes/chat/gifts/covers.
- Inbox light: 4 category icons (Comments&Likes, Gifts, New Friends, Visitors) with by_type unread, filtered lists + mark read per type; Official row.
- Lucky gifts (developer CRUD, return %; chance multipliers 1..500x avg=return%), cashback to sender, chat 'lucky' msg, LUCKY popup; gift qty up to 9999; Combo button (5s ring) + combo banners xN for all viewers.
- Owner: send VIP 1-9 with custom days (/admin/users/{uid}/vip-level), Track Uploader toggle; uploaders use /upload-track (upload only).
- Tests: iteration_6 backend 9/9 + regression, frontend 100%.

## Iteration 7 (2026-11) — Daily Check-in
- GET/POST /api/checkin (IST day, unique index user+day): fixed +100 coins, +20 active EXP per day. Popup on app open once/day (AppShell CheckinPopup, 'Baad mein' hides for the day) + Me page CheckinCard. Self-tested via curl + screenshot.

## Next / Backlog
- P1: TURN server for voice reliability, validate monotonic level config in Developer panel
- P2: create_room should not silently switch an existing room's mode
- P2: Pitch scoring during singing, duet mode, streaming (Range) audio endpoint

## Iteration 8 (2026-11) — in progress
- Fixed login 520: server.py had been corrupted (WS + startup tail) -> restored from git + reapplied family code (verified iteration_7).
- Family check-in (+50 coins/+10 heat, >50% members -> +100 bonus) + Family Ranking; Mic Edit page tabs Reverb(17)/Volume/EQ(11)/Effects(6)/BGM (lib/voiceFx.js), Developer Panel BGM upload. Verified iteration_7.
- NEW (untested until Razorpay keys): Razorpay UPI payments (/api/pay/config|order|verify|webhook, db.payments, idempotent fulfill), coin packs (SETTINGS.recharge_packs editable in Dev panel), VIP page /vip swipe cards PURCHASE/GIFT by user ID (price_inr, bonus_coins, days in Dev VIP Management), Recharge page = coin packs only.
- Singing mode: mic icon above host seat opens picker (search, Recommended, Uploaded, PICK), queue with DP/name, reorder/remove for host/owner/admin (/queue/reorder, DELETE /queue/{qid}); singer DP smaller/higher. Entry GIF half screen object-contain.
- Seat 3D emoji (Noto animated webp) on own seat tap (/rooms/{id}/emoji) + paid profile reactions coffee/rose/kiss/slipper... (/rooms/{id}/react, SETTINGS.reaction_price). Dev panel Track Uploader by user ID.
- Iteration 8 verified (17/17). Iteration 9: Manual UPI payments (no Razorpay keys): Dev panel upi_id/upi_name; users pay via QR / upi:// app button, submit UTR (POST /api/pay/upi, max 3 pending, unique UTR); developer approves/rejects in "UPI Payment Requests" (/api/dev/upi-payments) -> coins or VIP (level/days/bonus/frame) applied atomically. Razorpay code stays ready (auto-enabled when RAZORPAY_* keys added). Room emoji: smiley button in bottom bar opens bottom-sheet picker (32 Noto 3D emojis), overlay above avatar for everyone; reactions also overlay target seat. Verified iteration_9 (15/15 + frontend 100%).
## Backlog
- P1: Add Razorpay keys later for automatic verification; TURN server for voice
- P2: Cleanup soft-deleted BGM files; stale tests hardcoding 5000 welcome coins

## Iteration 11 (2026-11) — Rebrand to "Your Voice"
- Project restored from user zip into this pod (CRA/craco frontend, `yarn dev` = craco start; backend server.py + seed_data.py).
- App name -> "Your Voice" (browser title, favicon, Login header, Inbox official row). Opening splash (components/Splash.jsx) shows the uploaded mic logo + name ~2.2s on every app open, then the unchanged login/app.
- Intro redesigned after user's reference video (HappyVV-style): white screen, logo pop -> slide up + script tagline + bottom brand mark, ~3s, then login.

## Iteration 12 (2026-11) — New login page, Phone OTP, VIP luxury effects
- Login page (pages/Login.jsx): white intro-style, centred logo + "Your Voice", Gmail icon (existing Emergent Google auth) + Phone icon, small "Email se login karein" link (existing email/password + register).
- Phone OTP: Firebase Phone Auth (real SMS, invisible reCAPTCHA) -> POST /api/auth/phone {id_token}; backend verifies Firebase ID token (google.oauth2.id_token.verify_firebase_token, audience=FIREBASE_PROJECT_ID, sign_in_provider=phone), upserts user by `phone` (sparse unique index; synthetic email <digits>@phone.yourvoice.app) and sets the same JWT cookies. GET /api/auth/phone/config serves public web config from backend env FIREBASE_API_KEY / FIREBASE_AUTH_DOMAIN / FIREBASE_PROJECT_ID / FIREBASE_APP_ID (enabled=false until all set).
- VIP effects (components/VipFx.jsx + index.css): name effects VIP 3-9 (VipName: chat, seat, profile card, user profile, Me), chat bubbles VIP 3-9 (VipBubble), premium entry effects VIP 4-9 (Silver Comet, Golden Wings, Sapphire Portal, Royal Aurora, Diamond Storm, Imperial King) triggered on room "enter" when vip_level>=4 (shows equipped entry GIF in centre if any).

## Iteration 13 (2026-11) — Live 3D entries, readable VIP names, profile card, GIFs, English UI
- Owner role = VIP 9 by default (level_badges) and can ACTIVATE FREE any VIP level on Noble page (/vip/{level}/buy is free for owner, no downgrade block).
- Live entry effects VIP 4-9: AI 3D renders animated with Kling v3 (image-to-video) -> transparent animated WebP in frontend/public/vip/entry{lv}_anim.webp (still fallback entry{lv}.webp). 4 Silver Wolf, 5 Golden Supercar, 6 Blue Flame Tiger, 7 Purple Phoenix, 8 Diamond Lion King, 9 Imperial Golden Dragon. Noble page shows live preview + name + 3D bubble per level.
- VIP names: readable solid text (.vip-name > .vip-txt) with wind/fire glow layer behind. 3D chat bubbles (orn{lv}.webp ornaments) in room chat AND inbox DM.
- Room profile card: card-sized bottom sheet (avatar overlapping, name, badges, ID/city, bio, Followers/Recordings, @Reply / Send gifts / Profile / Follow, More options).
- CP seat line only between two seated users who are each other's cp_partner_id.
- GIF emoji (components/GifEmoji.jsx, Noto animated emoji CDN) in room chat + inbox; sent as text "[[gif:<code>]]".
- All UI/backend messages translated to English (song lyrics unchanged).

## Iteration 14 (2026-11) — Singing fixes, Start button, live voice FX, 3D emoji
- Room song flow: picked song = current_song with started_at=null (waiting). Singer taps Start (POST /api/rooms/{id}/song/start, singer only) -> started_at set, track+lyrics start for everyone, singer mic auto-on. Waiting >90s auto-skips.
- Singer leaving the room (POST /leave) or going stale (presence >30s) cuts the song for everyone (advance_song).
- Live voice effects in rooms: Wand icon (open-voice-fx-button, visible when mic on) -> VoiceFxSheet (Reverb / Equalizer / Effects, same presets as cover-song edit). useVoice routes mic through buildVoiceChain -> MediaStreamDestination, so peers hear the effected voice.
- Cover song: End button finishes immediately (no window.confirm, blocked in webviews); capture stop has 1.5s safety timeout; backing track stops instantly. Edit preview/backing track & BGM stop where the recorded voice ends (no leftover track when ending midway).
- GIF emoji removed -> 3D animated Fluent emoji (public/emoji3d/*.webp + thumb/) in room chat, inbox, and seat emoji (backend SEAT_EMOJIS = slugs). Chat token "[[e3d:<slug>]]".

## 2026-12-02 Color Card Game update
- Solo players can now win (weighted pick, ~95% long-run return, 4-card bets win ~68% of rounds)
- Fixed: house can't lose big when all 8 cards have bets (only "safe" cards can win)
- Rare cards: 45x ~1/hour (hard cap 2/hour), 25x ~2/hour (cap 2/hour) via GAME_WEIGHT + GAME_HOURLY_CAP
- Bet chips 50/100/500/1K/2K/5K/10K/20K
- Full-screen /game page (no bottom nav), home "Color Card" game tile row (like HappyVV), small round GAME icon in room
- Synthesized WebAudio: soft background music, timer tick (last 10s, urgent last 3s), select/chip/flip/win/lose sfx, music toggle (localStorage game_sound_on)
- Animations: timer ring countdown, selected cards bob, winning card pop/wiggle, coin rain on win
- Tested iteration_17 (100% pass)

## Dec 2026 updates
- Premium video entry effects (Store > Entry Effects): 4 videos ventry1-4 at 5L / 8L / 80L / 40L coins, 30 days, auto-equip, renew. In room: muted full-screen video, seats faintly visible, small name on top. Videos are cleaned (no player icons or text) and served from /ventry.
- Old 3D gifts replaced by 5 muted video gifts vg_1..vg_5 (1L to 5L) in /gifts3d/video.
- Group chats (/groups): create a group (max 10 per user), up to 500 members, invites, join, leave, remove members; send text, image, voice and 3D emoji; red packets (lucky or identical) paid in coins and opened as diamonds, unopened ones refunded after 24h; groups shown in Inbox with unread count; colourful animated 3D styling.
- Daily check-in gives a random reward: nothing / coins (50-500) / avatar frame / profile card / VIP1 for 3 days, plus 20 EXP.
- CP: 40 levels (3000 up to 40M affinity), one banner on the Me page using the user's heart design, Couple Guide. Daily affinity caps: gifts 150, inbox chat 50, duet cover 150 (stored in cp_daily).
## Backlog
- Delete or mute a group; mention members with @; push notifications for group messages

## 2026-12-02 (this pod) — Sheep Fight rework, smaller effects, crown badges, self gift
- Project restored from user zip (backend + frontend src/public). Fixed empty UploaderAdmin.jsx (Owner/Developer panel crash) by recreating Track Uploader by user ID.
- Sheep Fight like HAGO video: 2D canvas top-down field (5 lanes), 20Hz server physics; heavier stacks push fast (up to 20 u/s), equal stall; sheep speed by size (3-6s across); queue of 3 sheep + 2s cooldown (energy no longer gates); "No More Space" lane block; lane flash, dust, hit burst, -N damage floats; HP bars top/bottom with avatars; synthesized baa / bump / score / hurt / win-lose sounds + background music with toggles.
- Entry effects (video, VIP 4-9, GIF) and gift effects (video/3D/scenes/image) shown smaller.
- Wealth badge = crown by level: 1-9 black, 10-14 green, 15-19 purple, 20+ red. Charm badge crowns to level 100 (rose/pink/silver/blue/gold/rainbow); default 100 charm levels used when dev has none. Dev panel badge upload removed for wealth/charm. Compact pill badge (LevelCrown).
- Self gift: users can gift themselves in room ("Me" in gift drawer).
- Home revamp (HappyVV style): "Room" header with search + 3D animated trophy (opens Top Ranking: Wealth / Charm / Room / Family). Circles: My Room (sheet: my room, followed users' rooms, rooms where I'm admin; GET /api/home/quick), Friends, live followed friends (DP + Live, tap joins their room). Old home ranking strip and Me Ranking tile removed. /api/leaderboard kind=room added.
- Entry/gift effects resized like reference video: video entries/gifts fill lower ~70% full-width (top seats visible), name pill "entered the room"; VIP entry and 3D gifts bigger again but placed lower with lighter backdrop.
- 3D animated icons (HQ renders + float/swing/shine/sparkle CSS) for My Room, Friends, Trophy.
- Room bottom bar (reference video): comment icon opens floating comment input (3D GIF emoji button only for users NOT on a seat; seated users use the seat emoji), envelope icon with unread badge opens in-room Private Message sheet (inbox list + thread + reply via /api/inbox, /api/dm). Rotating game/event card (Color Card, Sheep Fight, banners) bottom-right. Seat gift points shown as animated pink chat-bubble pill (pops on change).
- Store: 5 new video entry effects (Ocean Surfer 1M, Cyber Jet 1.5M, Neon Supercar 2M, Sky Phoenix 3M, Spirit Lion 4M; 30 days; compressed to 540p in /public/ventry). "Send as gift" on every store item (frames, entry, room themes, profile cards) and video entries: enter friend's ID → POST /api/store/{id}/send or /api/entry-effects/{id}/send; coins charged to sender; recipient notified.
- Bottom nav: active tab rises into gradient bubble in a sliding bump (layoutId animation).
- Treasure Box: room gifting milestones 3M then +7M; 1M coins split randomly among first 40 looters (must be in room); chip in room top bar next to heat with progress / 60s timer; box falls from top on open; flying banner to all other rooms (tap to join); Top Looters list after close. APIs: GET /api/rooms/{id}/treasure, POST /api/rooms/{id}/treasure/{box}/loot. WS: treasure_open / treasure_loot / treasure_banner.
- DM Chat Details (/inbox/:id/details): search history, remarks, pin, mute, block (DM/media/calls), block calls, chat background, AI message translation (Gemini 3.5 Flash via EMERGENT_LLM_KEY, cached in db.translations), report, clear history (per user).
- Settings (/settings from Me gear): Account & Security (set/change password), Privacy (VIP Stealth Mode hides from room online list/friends live/profile visits; online status; VIP hide wealth/noble; accept calls; show follows; private message everyone/following/nobody; blocked users), General (chat font size), Notification toggles (notif_off), Feedback, Help Center FAQ, About + docs, Storage cache clear, Switch Account, Log Out.
- EMERGENT_LLM_KEY in backend/.env replaced with this account's universal key (old key from zip had zero budget).
- Room: Colour Card game exit only closes game (history state + X button); lucky gift % back badge + auto combo with Slow/1x/Fast speed; seat count 8/12/16 (12 needs VIP3+, 16 needs VIP4+, app owner bypass); invite button in bottom bar; back arrow beside DP removed; room DP opens owner profile; Today #rank pill + room gifting ranking sheet (spender/receiver × today/weekly/monthly/overall); Admin/Block/Mute lists with Remove Admin/Unblock/Unmute.
- Profiles: followers/following/gifters lists (privacy respected); Top Gifters strip on Me and user profile.
- Treasure: 60s countdown after box appears, then OPEN; loot window 60s.
- /mic singing page hides bottom nav, has back button.
- Storage fix: get_object falls back to TRANSLATE_LLM_KEY storage namespace (files uploaded during temporary key change); EMERGENT_LLM_KEY restored to original.
- PENDING (videos from user): singing-mode mic options page like video, room DP tap → full room settings page like video, cover song player like video.

## 2026-12-07 (iter 38+)
- Cover songs: 2-col cover-art grid (CoverCard/CoverList) everywhere; full-screen player /cover/:id (CoverPlayer.jsx) with animated scenes, song + BGM (admin /bgm track or built-in ambient pad fallback), gifts (POST /covers/{id}/gift), share (POST /covers/{id}/share), follow, like toast, comments, city rank pill, Sing/Duet, more-sheet.
- Colour Card: per-card total coins + players (card_totals), HOT badge, Repeat bet (POST /game/repeat, once per round), Top Winners deduped by user (top5 DPs + list).
- Sheep Fight: slower HAGO-like speeds (v 16/14/12/10, push 11); tick loop crash-safe; parallel broadcast; client WS auto-reconnect, throttled re-render, safe canvas frame.
- Performance: debounced/parallel room notify, online list limited to 60 + count, extra Mongo indexes, GZip, maxPoolSize 200, in-memory LRU cache for /api/files + 7-day immutable cache.
- Room game carousel: no remount (smooth crossfade, preloaded images).
- VIP 1/2 simple chat bubble (green/blue).
- Open findings: self-gift on own cover allowed; cover rank computation O(N); plays count on every view; gift sheet shows raw number for unlimited owner; HOT/my-bet badge overlap; cover top area looks empty.

## 2026-12-07 (iter 39-40+)
- Referral panel (dev grants access by ID; /referral 20 rows old+new ID; auto checks: temp email list, device_id shared, fp+same IP clone, old/new same phone, >7 days, already rewarded). Coins default 3M each (dev can change amounts). Dev section: no prefix/domain fields, "Send coins" button.
- Device tracking: lib/device.js -> POST /api/device/ping after login.
- Backpack page /backpack (items, video entries, VIP, received gifts). Inbox Gifts = song gifts only (room gifts type room_gift). VIP not buyable with coins (403), VIP tab removed from Store.
- Event banners: home carousel incl. built-in Invite & Earn; /event/:id full page (image, page image, text with links, link button); admin banner form has content/link/page image.
- Invite & Earn event /event/referral: 10th->10th, 3M each via panel only (self-claim removed, join endpoint 403), leaderboard of ok referrals in period, top3 20M/15M/10M auto payout (pool_loop).
- Golden Crystal pool gift (1000 coins, 30% to hourly global pool, 100/200/300 back, max 6 candidates/hour get exactly 500, DP golden frame FX 3s, pool badge+sheet, hourly random winner, pool_win banner in all rooms).

## 2026-12-07 updates
- VIP 1–9 entry previews now use new videos /ventry/vip{1-9}.mp4 (VIP1 = cat); old creature preview removed; room entry for any VIP plays its level video
- VIP Noble: VIP 1/2 name + chat bubble preview, frame/card tiles open full preview; VIP purchase auto-equips frame/entry/card + bonus coins
- Room header: gift-points (heat) chip removed, room rank trophy icon (#rank today) opens room ranking
- Daily reset at 12:00 AM IST (pool_loop → daily_reset, idempotent via db.meta): room heat, seat gift points, treasure progress; Colour Card top winners & Sheep stats show today only
- Home room cards + My Rooms list: gold/silver/bronze medal for today's top 3 gifting rooms (day_rank from gift_logs since IST midnight, 30s cache); top 3 sorted first in Hot list
- VIP1–5 entry videos re-cut: player play/pause icons, control bars, screen edges & frozen intro removed; entry videos pre-cached as blobs (warmVipEntries) and shown only once playing (no stutter)
- Room: Colour Card floating GAME icon and Ludo start button removed (Colour Card still via bottom event carousel/big-win banner)
- Daily check-in now always gives one: frame / entry effect / profile card / VIP1 / VIP2 (3 days), auto-equipped
- Developer panel: Welcome entry effect picker (+days) auto-active for new users (SETTINGS.welcome_ventry)
- Store buy / send-to-friend of frame/entry/card/theme and video entry send now auto-activate on the receiver's profile; VIP already auto-equips
- Inbox: Wallet Notification (recharge/welcome coins/referral/VIP daily/pool/red-packet refund/wealth coins), Event Center (new banner -> title+image+text card, opens /event/:id), Family Notification (join requests to owner+co-captains with tap-name Approve/Reject, approve/decline/leave/co-captain/invite/check-in bonus msgs); all use app icon DP /sys_icon.jpg (type wallet/event/family in notifications)
- Event Center also lists all running (non-deleted) banners + Invite & Earn event for users who joined later (merged in GET /notifications when types has event)
- Party page: official rooms 729501 & 475222 always pinned on top (PINNED_ROOMS / SETTINGS.pinned_rooms) with Official tag, no rank medal
- APK speed: static logo splash in index.html (no white screen), local /logo.jpg instead of remote image, splash 3s->1.8s, fonts non-blocking, route + Room lazy-loading (main bundle 270KB->192KB gzip)
- Room chat: new comments scroll only inside chat list (scrollTo on list, no scrollIntoView) so seats/stage never move up in any mode
- Room stage container no longer scrolls (overflow-hidden); chat area flex-1 min-h-0 — KTV/Battle panels and seats stay fixed, only comments scroll
- Voice: remote voices routed through Web Audio bus (gain+compressor, <audio> muted when ctx running); gain boosted x2.2 while own mic is on to counter Android call-mode volume drop
- Diamonds: gift receiver gets diamond_pct% (default 4% → 1M coin gift = 40K diamonds) for room + cover gifts; exchange has no upper limit (Exchange All works for any amount)
- Withdrawal: Diamond tab 'Withdraw Money' button → 'Coming soon' until developer enables; dev panel 'Diamonds & Withdrawal' section (diamond %, diamonds per ₹1, min ₹, ON/OFF toggle, pending UPI requests approve=paid / reject=refund); wallet notifications for each step
- Withdrawal daily max ₹ per user (withdraw_daily_max, 0=no limit, rejected ones don't count, resets 12AM IST); Wallet Diamonds tab shows Withdrawal History (Pending/Paid/Rejected) via GET /api/wallet/withdrawals
- Speed: uploaded images auto-shrunk (Pillow, max 1280px / avatars 640px, JPEG/WebP q82) on upload AND on first read of old big files (cached); big public banners compressed (sheep 818K->162K, cp 879K->209K); polling paused when app hidden; room cover/avatars lazy-load; VIP video pre-cache delayed 8s
- Device Ban (Owner/Admin panel): bans all devices (yv_device_id, sent as X-Device-Id header) of a user + every ID seen on them; banned device can't login/register/use any ID (403); unban button. Fingerprint NOT used for blocking (same phone models collide)
- Developer panel 'Reset App Data' (type RESET): deletes bot/test IDs (starvibe.app/test.com/x.com/example/temp-mail/TEST_) + their rooms (official rooms kept), sets all users' coins/diamonds/levels/VIP/items to 0, clears gift/wallet/game/check-in history; IDs unchanged. Already run once on preview
- Developer panel VIP Management: 'Daily coins' column per VIP (same daily_coins used by auto daily payout); Noble card shows highlighted 'X coins every day · total in N days'
- CP gifts: cp_1 Moonlight Wheel (520K) & cp_2 Rain Dancer (1.314M) video gifts (/gifts3d/cp), new 'CP Gifts' tab; only users with cp_partner_id can send (400 otherwise)
- Gift drawer tiles cleaned (no LUCKY/% back/POOL/3D badges)
- 3D/video + CP gifts: full screen in own room + cross-room GiftFlyBanner (gift_banners collection, state.gift_banner, 12s window) flying right→left with sender + receiver names, GO button to join; normal & lucky gifts no longer full screen (side combo banner only), Lucky win popup moved to left side
- Chat extras (components/chat/ChatExtras.jsx): personal GIF library (POST/GET/DELETE /api/me/gifs, token [[img:/api/files/..]]) with GIF button in room/group/DM, typing suggestion strip (built-in 3D stickers + my GIFs by keyword), paste image/GIF from keyboard (Gboard) → upload+send; ShareCard renders room/sheep/song/cover links in group/DM/room; Share to my groups in Room share, Sheep party, Cover More sheet; VIP chat bubble in group chat. Tenor/Google GIF search NOT added (needs API key)
- Moderation (backend/moderation.py): instant local Hindi/Hinglish/English abuse filter blocks room chat/DM/group text (400); AI recheck (gpt-5.4-mini, Emergent key) runs in background and deletes flagged messages (room clients drop via 'remove' msg); AI image check blocks sexual photos on avatar/profile bg/room cover/DM/group/GIF/family/song cover uploads. NOTE: Universal key budget was 0 at time of build → AI parts skip until balance added. Videos not AI-checked.
- Login with ID number or email + password; IP-level lockout (20 fails/15 min) besides per-ID lockout (5/15 min); set-password no longer needs email
- Auto-mute: 3 blocked abusive messages within 1 hour (instant filter or AI recheck) → chat_mute_until = 10 min for room chat, DM and group; system notice sent; strikes reset after mute
- Golden Crystal pool reworked: full gift price goes to pool; every gift gives sender 500/900/1000 back (weights 45/35/20) deducted from pool (never below 0); any 500 roll → candidate (no limit, once per user); hourly one random candidate wins remaining pool
- VIP auto frame: vip_slot_url() default /vip/orn{max(3,lv)}.webp when owner hasn't uploaded VIP frame; applied in apply_vip, admin vip-level grant (fixed by tester), backpack VIP tab; startup backfill fix_vip_frames
- Firebase Phone Auth: backend env FIREBASE_AUTH_DOMAIN/PROJECT_ID/APP_ID/STORAGE_BUCKET/MESSAGING_SENDER_ID set; FIREBASE_API_KEY requested via secure card; existing /auth/phone/config + /auth/phone (google-auth verify_firebase_token) + Login PhoneLogin; device-ban check added to phone login
- Phone config now strips quotes and only enables when FIREBASE_API_KEY looks real (AIza…, ≥35 chars); friendly Firebase error messages. Saved key was placeholder 'AIza...' → re-requested. Firebase console needs Phone provider enabled + authorized domains (preview + sheep-fight-game.emergent.host)
- Dec 9 batch: Me Visitors list (connections kind=visitors); Backpack VIP tab lists ALL VIPs owned (vip_owned map) with Use/Remove for frame/entry/card (POST /api/me/backpack/vip-item); room setting 'Disable entry effects' (room.no_entry_fx); room top shows online count (max of room.online, online list); bottom bar: room users list sheet (Users icon), personal 3D gift effect toggle (localStorage hide_gift_fx; sender always sees own), Leave seat button; Pool badge moved below stage; Music: playlist up to 50 files with prev/next/auto-next/remove; voice: peer rebuild after 6s disconnect + AudioContext resume on focus/visibility; battery: CSS animations paused when hidden, speaking detection 400ms & skipped when hidden; Colour Card bets 200000/500000; Store items have owner-set days (Form days, 0=permanent, timed_items expiry sweep in pool_loop, store card shows days); family badge (FamilyChip) on profile & Me
