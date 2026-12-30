# Optional Cloud Sync (Bring Your Own Firebase — Google Sign-In Only)

By default, **Untitled Fiction Studio** is 100% local, offline, and file-first — it makes zero network calls and requires no accounts.

If you want to draft on another computer in Chrome **and** stay synchronized with your offline-first MacBook `.app` (including plane mode with conflict-safe version snapshots), you can connect **your own** Google Cloud / Firebase project. Nothing in this repository is tied to any shared backend: you own your data, authentication, and billing/free-tier budget.

### Security Model at a Glance
- **Google Sign-In only:** No passwords are created, stored, or sent over localhost.
- **Memory-only browser sessions:** Cloud Mode uses Firestore `memoryLocalCache()` — zero manuscript prose is persisted to Chrome's IndexedDB on shared or work computers, and signing out immediately clears all drafts from memory.
- **Explicit MacBook link confirmation:** Linking the MacBook `.app` via browser handoff requires an explicit confirmation click in Chrome, strict origin + CSRF nonce matching, and server-side token verification.
- **Private credential storage outside `~/Documents`:** Local OAuth tokens are stored with `0600` permissions in `~/Library/Application Support/UntitledFictionStudio/` (macOS) or `~/.config/untitled-fiction-studio/` (Linux) so iCloud Drive and workspace backups never copy them.
- **Locked-down local server:** Local API calls require a per-launch cryptographic session token (`X-Studio-Token`), strict `Host` validation (blocking DNS rebinding), and zero wildcard CORS.

---

## 1. Create Your Own Firebase & Firestore Database

1. Create a Google Cloud / Firebase project in the [Firebase Console](https://console.firebase.google.com/) (or via `gcloud`).
2. Enable **Authentication** → **Sign-in method** → turn on **Google** only (leave Email/Password disabled).
3. Register a **Web App** in Firebase Console → Project Settings and copy its SDK config JSON.
4. Create a named Firestore database (e.g., `untitled-fiction-studio-db`) in your preferred region (for example `us-east1`).

---

## 2. Configure Your Local Copy (Gitignored)

Copy the example config and paste your own Firebase Web App values:

```bash
cp firebase-applet-config.example.json firebase-applet-config.json
```

Fill in your `apiKey`, `appId`, `authDomain`, `messagingSenderId`, `projectId`, `storageBucket`, and `firestoreDatabaseId` (`"untitled-fiction-studio-db"`).

*(These files are listed in `.gitignore` and `.gcloudignore` so your personal project configuration is never committed to Git or leaked into public builds.)*

---

## 3. Deploy Firestore Security Rules (Single-Owner Lock Recommended)

The included [`firestore.rules`](firestore.rules) enforces verified-email authentication, strict per-user isolation (`ownerId == request.auth.uid`), `{uid}__{slug}` document-ID binding, immutable creation metadata, integer timestamps, and strict schema bounds.

> **Single-owner lock (strongly recommended for personal hosting):** To guarantee nobody else can read or write to your personal Firebase project even if they visit your Cloud Run URL, add your Google email inside `isAuthenticated()` in your deployed copy (e.g. `firestore.personal.rules`, which is gitignored):
> ```cel
> function isAuthenticated() {
>   return request.auth != null
>     && request.auth.token.email == 'you@example.com'
>     && request.auth.token.email_verified == true;
> }
> ```

Deploy the rules to your database:

```bash
gcloud alpha firebase security-rules release \
  "cloud.firestore/untitled-fiction-studio-db" \
  --source=firestore.personal.rules \
  --project="YOUR_PROJECT_ID" --quiet
```

---

## 4. Deploy the Hosted Browser Studio to Cloud Run

Copy `firebase-applet-config.json` into `studio_harness/firebase_config.json` (gitignored) and deploy directly from source with zero pip dependencies:

```bash
cp firebase-applet-config.json studio_harness/firebase_config.json

gcloud alpha run deploy untitled-fiction-studio \
  --project="YOUR_PROJECT_ID" \
  --source . --no-build --base-image=python313 --run-upload \
  --region=us-east1 --allow-unauthenticated \
  --set-env-vars STUDIO_CLOUD_MODE=1 --quiet
```

Add your deployed Cloud Run HTTPS URL (and any custom domain) under **Firebase Console → Authentication → Settings → Authorized domains** so Google Sign-In works in the browser.

---

## 5. Connect Your Offline-First MacBook App

You have two ways to link your MacBook `.app` to **your** Firebase project:

- **Option A — In-App Setup (recommended, no rebuild needed):** Open Untitled Fiction Studio on your Mac, click **cloud sync** in the bottom-right corner, paste your Firebase Web App JSON config + your hosted Cloud Run HTTPS URL, click **save firebase config**, and click **connect with google (in browser)**. Confirm the link prompt in your browser.
- **Option B — Bundled into your personal `.app` build:** Place your gitignored `studio_harness/firebase_config.json` and `studio_harness/cloud_url.txt` in place, then run `bash packaging/macos/build_macos_app.sh --bundle-personal-cloud`. *(Default builds without `--bundle-personal-cloud` always strip personal Firebase configs so public release `.app` bundles stay 100% clean.)*

Once signed in:
- Offline edits on your MacBook always save immediately to `~/Documents/StoryStudio` (`offline · saved locally`).
- When Wi-Fi returns, two-way sync reconciles with your Firestore database.
- If the same version was edited differently both offline and in Chrome, **neither draft is overwritten** — the colliding edit is preserved as a new version snapshot (e.g., `v3`) with a provenance note so you can compare both side-by-side.
