# Changelog

## [0.8.0]

### Added
- **Extension calling** (`extension_calling`) and **Call menu** (`call_menu`), two switches that are always visible in the add-on's configuration. With extension calling alone, callers hear only ringing, and those who know an extension can enter it. With the menu too, a greeting tells them. The menu does nothing without extension calling. Both are off at first.
- Lists of accepted callers: `home_assistant_callers` for the Home Assistant extension, and `callers` on any other extension.
- `auto_answers` on an extension, for a phone or app that picks up by itself.
- Callers can also enter an extension while the usual phones are ringing.

### Changed
- The Home Assistant extension no longer rings for ordinary calls, even when it is in `ring_on_incoming`, because it picked up every call at once. It is reached only by a caller on its list who enters it.
- `outside_extensions` no longer turns the menu on. Turn on `extension_calling` and `call_menu` instead. The list limits which extensions can be entered, and empty now means all of them.

## [0.7.0]

### Added
- The gateway tells Home Assistant who is calling as soon as a call to your Google Voice number comes in, which extension answers it and when it ends. The Google Voice integration 0.9.0 shows it in its incoming call sensor. It works with an empty `call_numbers` too. Not yet tried with a real call.

## [0.6.0]

### Added
- People who call your Google Voice number can enter an extension on their keypad and ring only that phone. List the extensions they may enter in the new `outside_extensions` option. The gateway then answers every incoming call with a short menu, so your other Google Voice devices stop ringing and Google's voicemail no longer picks up. Callers who enter nothing ring `ring_on_incoming` as before. The list is empty at first, which means no menu. Not yet tried with a real call.
- The log says when Google sends no key presses with an incoming call.

## [0.5.0]

### Added
- The `hide_caller_id` option (**Hide my number**) makes all calls out show up as a private number, from phones and from Home Assistant. It is off by default, because many phones block private callers.

### Fixed
- Calls from `google_voice.place_call` showed up as a private number, which many phones block. The gateway sent Google the name "Anonymous" with them. They now go out the same way as calls from a phone on the gateway, which show your Google Voice number.

### Changed
- The result of a completed call says that the message may have gone to voicemail.

## [0.4.0]

### Added
- Home Assistant and Jarvis can have the gateway call a number and speak a message, with the `google_voice.place_call` action of the Google Voice integration 0.7.0. The new `call_numbers` option lists the numbers it may call, or `any`. It is empty at first, which means none. Emergency, premium and foreign numbers are never called this way. Not yet tried with a real call.

### Changed
- Ports 5091 and 5092 are now used on this machine, so `sip_port`, `relay_port` and the audio ports can't be set to them.

## [0.3.1]

### Fixed
- After the add-on restarted or updated, calls to a phone failed with "Could not create dialog to invalid URI '101'" until the phone signed in again. Registrations are now kept in the add-on's own data. Each phone has to sign in once more after this update. Phones that use TCP still have to reconnect after a restart.
- A call now rings every address a phone is signed in from. Before, an old address could take the call when the phone had moved to a new one.
- Stopping the add-on took 10 seconds and ended with Asterisk being killed. It now stops cleanly in about a second.

### Changed
- When no phone that should ring is signed in, the log says so: "Call not delivered: 101 not signed in to the gateway".

## [0.3.0]

### Fixed
- Incoming Google Voice calls dropped when answered, with "Unable to find a codec translation path: (ulaw) -> (opus)". Google's calls carry Opus only, and Alpine's Asterisk can't convert Opus. The add-on now uses Ubuntu 24.04's Asterisk 20, which can, and converts Opus for phones that only speak ulaw or G.722.

### Added
- Several codecs at once: every extension offers `opus,g722,ulaw,alaw`, or the list in the new `codecs` option, and each extension can set its own. An Opus phone gets Google's audio straight through. Others get it converted, and phones with different codecs can ring for the same call.
- Calls out offer Google the phone's own codec first, then Opus, G.722, ulaw and alaw.

### Changed
- The add-on is built on Ubuntu 24.04 instead of Alpine. The first build takes a few minutes longer.

## [0.2.1]

### Added
- The log says whether Google Voice accepted the sign-in, and shows Asterisk's sign-in state every time it changes. Calls are logged with the last four digits of the number.

### Changed
- Asterisk loads only the modules the gateway uses and logs only notices, warnings and errors, so the log is a few lines instead of hundreds.
- Calls to and from Google Voice prefer ulaw audio over Opus, which Alpine's Asterisk may not be able to convert.

## [0.2.0]

### Added
- `google_voice_mode: web` connects to Google Voice the way its web app does, through a relay to Google's SIP WebSocket, with WebRTC audio. It uses the sign-in for calls that the Google Voice integration 0.5.0 keeps up to date, and reloads when it changes. It signs in the way the web app does, including its Contact parameters, User-Agent, the Service-Route for new calls and keep-alives. Not yet tried against Google.

## [0.1.0]

First version. Experimental.

### Added
- A SIP server for phones, softphones, Jarvis and Home Assistant's VoIP integration, with calls between extensions.
- An experimental Google Voice trunk through Google's GVSIP service. It is untested with a real account, and Google may refuse it.
