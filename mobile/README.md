# Žalia Kopa Darbai: iPhone and Android app

A small native app (Capacitor 8) that opens **https://darbai.zaliakopa.lt** full screen, with the
app icon, a splash screen and native push notifications. The website itself is unchanged: every
update deployed to Fly.io shows up in the app at once, with no new store release.

- App ID (both stores): `lt.zaliakopa.darbai`
- Name: **Žalia Kopa Darbai**
- Publisher: Netrunas (Apple Developer and Google Play accounts as an organization)
- iPhone: App Store, **unlisted** (only people with the link find it). Android: Google Play.

## How notifications work in the app

Inside the app the website's Web Push is not available, so the page asks the app for a Firebase
(FCM) token and sends it to `/api/push/native`. The server stores it with the other devices of
that person (endpoint `fcm:<token>`) and sends to it through Firebase (`zkbot/fcm.py`), the same
messages as Web Push: title, text, the page to open, and the unread count on the app icon.
The server needs the `FCM_SERVICE_ACCOUNT` secret (see step 6).

## Builds (no Mac needed)

`.github/workflows/mobile.yml` builds both apps on GitHub:

- every pull request that changes `mobile/`: an unsigned check build of both apps;
- **Actions → Mobile apps → Run workflow**, and every merge to `main` that changes `mobile/`:
  signed builds, the iPhone app uploaded to **TestFlight**, the Android app to the Play Console
  **internal testing** track (as a draft until the app is published; then set the repository
  variable `PLAY_RELEASE_STATUS` to `completed`).

The version shown in the stores is `version` in `mobile/package.json`; the build number is the
workflow run number. macOS build minutes count 10× against GitHub's free minutes for private
repositories, so iPhone builds run only when needed.

## One-time setup (Linas)

Add every secret in GitHub → this repository → **Settings → Secrets and variables → Actions →
New repository secret**. Paste the whole file content as the value. Never put them in chat or in
a file in the repository.

### 1. Accounts (Netrunas)

1. D-U-N-S number for Netrunas: <https://developer.apple.com/enroll/duns-lookup/>.
2. Apple Developer Program as an organization (99 USD a year): Apple Developer app → Enroll.
3. Google Play Console as an organization (25 USD once): <https://play.google.com/console/signup>.
4. A short letter from Žalia Kopa allowing Netrunas to publish the app under its name and logo
   (Apple may ask for it in review).

### 2. Apple: the API key for builds

App Store Connect → **Users and Access → Integrations → App Store Connect API → Team Keys** →
generate a key with **Admin** access (needed so the build can create signing certificates).

- `ASC_KEY_ID`: the key's ID
- `ASC_ISSUER_ID`: the Issuer ID shown above the list
- `ASC_KEY_P8`: the content of the downloaded `AuthKey_XXXX.p8` (it can be downloaded only once)
- `APPLE_TEAM_ID`: Membership details → Team ID (10 characters)

Then App Store Connect → **Apps → + → New App**: iOS, name *Žalia Kopa Darbai*, language
Lithuanian, bundle ID `lt.zaliakopa.darbai` (if it is not in the list yet, run the workflow once:
the build registers it), SKU `zk-darbai`.

### 3. Apple: the push key for Firebase

developer.apple.com → **Certificates, Identifiers & Profiles → Keys → +**, tick **Apple Push
Notifications service (APNs)**, download the `.p8`, note its Key ID. It goes into Firebase in step 4.

### 4. Firebase (free)

<https://console.firebase.google.com> → Add project *zalia-kopa-darbai* (Analytics not needed).

1. Add an **iOS app**, bundle ID `lt.zaliakopa.darbai` → download `GoogleService-Info.plist` →
   secret `FIREBASE_IOS_PLIST` = its content.
2. Add an **Android app**, package `lt.zaliakopa.darbai` → download `google-services.json` →
   secret `FIREBASE_ANDROID_JSON` = its content.
3. Project settings → **Cloud Messaging** → Apple app configuration → upload the APNs key from
   step 3 with its Key ID and the Team ID.
4. Project settings → **Service accounts → Generate new private key** → secret
   `FCM_SERVICE_ACCOUNT` = the JSON content. The deploy workflow copies it to Fly.io.

### 5. Android: the upload key

Run once on the Mac (or ask Claude to run it there through Remote Control):

```bash
keytool -genkeypair -v -keystore zk-upload.keystore -alias zk-upload -keyalg RSA -keysize 2048 -validity 10000
base64 -i zk-upload.keystore | pbcopy   # now paste it as ANDROID_KEYSTORE_BASE64
```

- `ANDROID_KEYSTORE_BASE64`: the copied text
- `ANDROID_KEYSTORE_PASSWORD`: the password you chose
- `ANDROID_KEY_ALIAS`: `zk-upload`

Keep `zk-upload.keystore` and its password in the password manager. Google Play signs the app
itself (Play App Signing); this key only proves uploads come from you, and Google can reset it.

### 6. Google Play

1. Play Console → **Create app**: *Žalia Kopa Darbai*, Lithuanian, App, Free.
2. The first build has to be uploaded by hand: run the workflow, download the
   `android-aab-…` file from the run's page, and upload it in **Testing → Internal testing →
   Create new release**.
3. For automatic uploads: Google Cloud console (same Google account) → create a **service
   account** with a JSON key, then Play Console → **Users and permissions → Invite new user** →
   that service account's e-mail, with *Release apps to testing tracks* and *Manage testing
   track releases* for this app. Secret `PLAY_SERVICE_ACCOUNT_JSON` = the JSON content.

### 7. Store listings and review

- Screenshots (iPhone 6.9" and Android phone), short and full description in Lithuanian,
  privacy policy URL (e.g. `https://zaliakopa.lt/privatumas`), support URL.
- Apple **App Review Information**: a test PIN for a demo cleaner account with sample jobs, and
  a note that the app is for Žalia Kopa staff, with the letter from step 1.4.
- Apple: after the first approval, request **unlisted distribution**:
  <https://developer.apple.com/support/unlisted-app-distribution/>.
- Google: Data safety form, content rating, target audience (adults), "App access" with the
  same test PIN.

## Working on the app itself

Only needed when changing the native part (icons, plugins), not for website changes.

```bash
cd mobile
npm install
npx cap sync          # after changing capacitor.config.json or plugins
npm run assets        # after changing assets/icon-*.png or assets/splash*.png
```

`npx cap open ios` / `npx cap open android` open the projects in Xcode / Android Studio.
For a local iPhone build, put a real `GoogleService-Info.plist` in `ios/App/App/` first.
