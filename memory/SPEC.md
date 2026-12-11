# Your Voice — spec
See memory/PRD.md for full features/architecture and memory/test_credentials.md for logins.
- Branding: APP_NAME / APP_TAGLINE / APP_LOGO in frontend/src/components/Splash.jsx. Intro (data-testid app-splash, ~3s, tap to skip): white screen, logo pops in centre (0-1s), glides up + handwritten tagline "Apni awaaz, apna andaaz" (Dancing Script) with drawn underline + bottom logo+name (1-3s), then fades to login/home.
- Login: Gmail (Emergent Google) / Phone OTP (Firebase) / Email link. Phone needs backend env FIREBASE_API_KEY, FIREBASE_AUTH_DOMAIN, FIREBASE_PROJECT_ID, FIREBASE_APP_ID.
- VIP FX: components/VipFx.jsx — VipName (VIP3-9, readable), VipBubble (VIP3-9, room + DM), VipEntryEffect (VIP4-9 live animated webp, testid vip-entry-<lv>). Owner = VIP9 free. 3D emoji: components/Emoji3D.jsx ([[e3d:slug]] text). Room song waits for singer Start (/song/start); live voice FX via VoiceFxSheet.
