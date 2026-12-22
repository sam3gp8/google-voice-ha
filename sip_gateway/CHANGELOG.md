# Changelog

## [0.2.0]

### Added
- `google_voice_mode: web` connects to Google Voice the way its web app does, through a relay to Google's SIP WebSocket, with WebRTC audio. It uses the sign-in for calls that the Google Voice integration 0.5.0 keeps up to date, and reloads when it changes. It signs in the way the web app does, including its Contact parameters, User-Agent, the Service-Route for new calls and keep-alives. Not yet tried against Google.

## [0.1.0]

First version. Experimental.

### Added
- A SIP server for phones, softphones, Jarvis and Home Assistant's VoIP integration, with calls between extensions.
- An experimental Google Voice trunk through Google's GVSIP service. It is untested with a real account, and Google may refuse it.
