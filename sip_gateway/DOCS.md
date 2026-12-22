# Google Voice SIP gateway

A SIP server for your home. Phones, softphones, Jarvis and Home Assistant's
VoIP integration sign in to it and can call each other. Calls to and from your
Google Voice number go through an experimental trunk that may not work, see
[Google Voice](#google-voice).

## Install

1. In Home Assistant, open **Settings > Add-ons > Add-on store**, then the
   menu, **Repositories**, and add `https://github.com/sam3gp8/google-voice-ha`.
2. Install **Google Voice SIP gateway**. It is built on your machine, which
   takes a few minutes.
3. In its **Configuration** tab, give each extension a password of at least
   8 characters, then start it. The log lists the extensions it set up.

## Sign in a phone or app

| Setting   | Value                                   |
|-----------|-----------------------------------------|
| Server    | Your Home Assistant's address           |
| Port      | 5070 (the `sip_port` option), UDP or TCP |
| User name | The extension number, such as `101`     |
| Password  | That extension's password               |

Dial another extension's number to call it.

The gateway remembers signed-in phones when the add-on restarts or updates, so
calls reach them right away. That needs UDP. A phone on TCP loses its
connection in a restart and gets calls again once it reconnects.

Every extension offers several codecs at once, best first: `opus,g722,ulaw,alaw`
unless you set `codecs`. Each extension can have its own list too, such as
`codecs: ulaw` for an old phone. Asterisk converts between them, so phones with
different codecs can ring for the same call, and a call can go between any two.

Google Voice's calls carry Opus. A phone that speaks Opus, such as
Grandstream's WP816, gets it straight through with no conversion. Others get
G.722 or ulaw, converted by Asterisk. Calls out offer Google the phone's own
codec first, then the rest.

## Home Assistant and Jarvis

Set `home_assistant_extension`, for example to `200`, to let any extension
call Home Assistant's [VoIP integration](https://www.home-assistant.io/integrations/voip/),
where Assist answers. The integration listens on port 5060, which is why this
add-on uses 5070. The first call shows up as a new VoIP device in Home
Assistant, which you have to allow before it answers.

Jarvis, or any other app that speaks SIP, signs in like a phone with an
extension of its own.

Add the Home Assistant extension to `ring_on_incoming` to have Assist answer
calls to your Google Voice number. Home Assistant can only call extensions, not
outside numbers.

## Google Voice

`google_voice_mode` picks how the gateway reaches your Google Voice number.

### web (recommended)

The gateway connects the way Google Voice's web app does: SIP over a WebSocket
to `wss://web.voice.telephony.goog/websocket`, with WebRTC audio. Outside
numbers dialed as `5551234567`, `15551234567`, `+15551234567` or `011…` go out
on your Google Voice number, and calls to your number ring `ring_on_incoming`.

It needs:

- The Google Voice integration 0.5.0 or later, signed in to the same account.
  It fetches Google's sign-in for calls, which lasts 48 hours, renews it a day
  before it runs out, and saves it where this add-on reads it. The add-on
  picks up a new sign-in within a minute.
- Calling from the web turned on for the account. **Google Voice: Check
  calling** should list a Web device with inbound and outbound calls enabled.
  If it doesn't, open voice.google.com once and allow the microphone.

Asterisk cannot open a WebSocket itself, so a small relay inside the add-on
carries its SIP to Google. It listens on `relay_port` (5090) on this machine
only. It signs in the way the web app does: the same SIP domain, digest
sign-in, Contact parameters, User-Agent and client header, the Service-Route
Google gives for new calls, and keep-alives every two minutes. Google sees the
gateway as one more browser with its own device id.

Until the integration has saved a sign-in, the log says it is waiting and only
calls between extensions work.

The add-on log says how the sign-in went:

- `Google Voice accepted the sign-in. Calls can come in and go out.`
- `Google Voice refused the sign-in: 403 Forbidden`, or another reason.
- `Google Voice sign-in: Registered` (or `Rejected`, `Unregistered`), Asterisk's
  own state, checked every minute and logged when it changes.

Calls show up as `Outgoing call to …5678`, `Incoming call from …4321` and
Google's answer, with only the last four digits.

### gvsip (old)

Signs in to Google Voice's SIP service the way Obihai devices did, using
Asterisk's built-in Google sign-in. It needs an OAuth refresh token, client ID
and client secret that Google issued for that service. Google asked in 2018
that Asterisk stop using it, and Obihai's Google Voice support ended in 2024,
so it is unlikely to work.
