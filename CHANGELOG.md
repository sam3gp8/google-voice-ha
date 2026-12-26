# Changelog

## [0.9.0]

Home Assistant and Jarvis can announce who is calling.

### Added
- An incoming call sensor, `sensor.google_voice_incoming_call`. It is `ringing`, `answered` or `idle`, with the caller's name and number and the extension that answered as attributes. It needs the SIP gateway add-on 0.7.0 and is unavailable without it. Not yet tried with a real call.
- A `google_voice_incoming_call` event for each new call.
- Names for callers: open the integration's **Configure** and add entries such as `Mom: +15551234567`.

## [0.8.0]

Calls can use a specific voice.

### Added
- `google_voice.place_call` takes an optional `voice`, the ID of one of the speech engine's voices, such as `en_US-ryan-high` in Piper. Without it, the engine's default voice speaks, as before. If the engine doesn't have the voice, the action fails and no call is placed.

## [0.7.0]

Home Assistant and Jarvis can call a number and speak a message.

### Added
- `google_voice.place_call` calls a US or Canadian number from your Google Voice number, speaks a message with Home Assistant's text-to-speech and hangs up. It returns how the call went, and fires the same as the event `google_voice_call_ended`. It needs the SIP gateway add-on 0.4.0, with the numbers it may call in the add-on's new `call_numbers` option. Not yet tried with a real call.

## [0.6.0]

Every incoming text is reported, so automations and Jarvis do not miss one.

### Added
- A `google_voice_message_received` event for each new incoming text, with the sender, the text and the conversation. Unlike the latest message sensor, it also covers several texts that arrive within a minute and the same text sent twice. Texts you send, calls, and messages already in the inbox when Home Assistant starts are not reported.

## [0.5.0]

Groundwork for calls through the SIP gateway add-on's web mode. Not yet tried against Google.

### Added
- The integration fetches Google's sign-in for calls the way Google Voice's web app does, with a device id of its own, and keeps it in Home Assistant's private storage for the SIP gateway add-on. It lasts 48 hours and is renewed a day before it runs out.

## [0.4.2]

Check calling asks Google the right way and shows more.

### Fixed
- Check calling now gets the full account from Google, not only the number.
- Google refused the calling sign-in request with `INVALID_ARGUMENT`. Check calling now tries several request layouts, using the browsers already set up for calls on the account, and shows Google's answer to each.

### Added
- Check calling lists the browsers set up for calls, whether each can make and take calls, and which calling features the account supports.

## [0.4.1]

The Google Voice icon and a Buy Me a Coffee link.

### Added
- Home Assistant 2026.3 and later shows the Google Voice icon for the integration.
- A Buy Me a Coffee link in the README and the GitHub Sponsor button.

## [0.4.0]

Groundwork for calls. Calls do not work yet.

### Added
- `google_voice.probe_calling`, a read-only action that shows how Google offers calling to the account, with secrets hidden. It places no call.
- A SIP gateway add-on in `sip_gateway`, with its own changelog.

## [0.3.2]

The first version confirmed with a real Google account: signing in, reading the inbox and sending a text to a phone number.

### Fixed
- Google refused every message with HTTP 400, `INVALID_ARGUMENT`, because the message number was sent in the wrong form.
- Phone numbers work with or without `+1`, spaces and dashes.
- The latest message sensor shows the text of a picture message, not "MMS Received".

## [0.3.1]

Reload the browser extension after updating, it changed too.

### Fixed
- The browser extension did nothing if Google set the sign-in cookie for all of google.com.
- The extension ignores a token left over from an earlier try.
- The waiting screen now says that Google's page keeps loading, and what to do if the extension does not react.

## [0.3.0]

Sign-in works with a real account. Sending does not work before 0.3.2.

### Added
- A browser extension for Chrome and Edge that takes the sign-in cookie from Google and hands it to the setup dialog, so there is no need for developer tools.

### Changed
- If Google accepts the sign-in but the inbox cannot be read, the account is saved and Home Assistant keeps retrying. A new sign-in is not needed.

### Fixed
- Google Voice refused every request with HTTP 403, "Requests from this Android client application are blocked".
- The sign-in choices had no text after updating from an older version.

## [0.2.0]

Google refuses every request from this version. Use 0.3.2 or later.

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
