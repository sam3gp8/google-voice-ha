# Changelog

## 0.3.0

Signing in with a real Google account is still unconfirmed.

### Added
- A browser extension for Chrome and Edge that takes the sign-in cookie from Google and hands it to the setup dialog, so there is no need for developer tools.

### Fixed
- The sign-in choices had no text after updating from an older version.

## 0.2.0

Sign-in and sending have only been tested with simulated Google replies, not yet with a real Google account.

### Added
- Install from a GitHub link in the Home Assistant Marketplace, or through HACS.
- Home Assistant can ask you to sign in again when Google rejects the saved sign-in.
- README with install and usage steps, and automated tests.

### Changed
- Setup now has a separate short form for each sign-in method. The Android ID is only asked for with an existing master token.
- `google_voice.send_sms` needs either `recipient` or `thread_id`, not both.
- Now requires gpsoauth 2.0.0 or newer.

### Fixed
- Message text and conversation ID were swapped when sending.
- `notify.google_voice` now loads.
- Unread conversations are now counted correctly.
- The latest message sensor now uses the newest conversation.
- A failed setup step no longer uses up a sign-in token Google already accepted, if you retry in the same window.

### Security
- Google's full sign-in response, which can contain tokens, is no longer logged.
