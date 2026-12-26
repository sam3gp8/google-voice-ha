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

Assist picks up as soon as it is called, so the Home Assistant extension does not
ring for ordinary calls to your Google Voice number, even if it is in
`ring_on_incoming`. To reach Assist from outside, turn on
[extension calling](#let-outside-callers-enter-an-extension) and list your own
number in `home_assistant_callers`. Home Assistant can only call extensions, not
outside numbers.

## Let outside callers enter an extension

Calls to your Google Voice number normally ring every phone in
`ring_on_incoming`. Two switches let callers reach a single extension by
entering its number on their keypad:

| `extension_calling` | `call_menu` | What a caller gets                               |
|---------------------|-------------|--------------------------------------------------|
| off                 | off or on   | The usual phones ring. Extensions can't be entered. |
| on                  | off         | A secret menu: they only hear ringing, but can enter an extension they know while it rings. |
| on                  | on          | "If you know your party's extension, you may dial it at any time." After 4 seconds without a key the usual phones ring, and an extension can still be entered. |

After a wrong number, or when nobody picks up, a caller can try again, three
times at most.

### Who may enter what

| Extension                       | Who can enter it                              |
|---------------------------------|-----------------------------------------------|
| A phone                         | Everyone, or only its `callers` if it has any |
| One with `auto_answers: true`   | Only its `callers`                            |
| `home_assistant_extension`      | Only `home_assistant_callers`                 |

```yaml
extension_calling: true
call_menu: false
home_assistant_extension: "104"
home_assistant_callers:
  - "+15551234567"
extensions:
  - number: "101"
    name: Kitchen
    password: a-long-password
  - number: "103"
    name: Jarvis
    password: another-password
    auto_answers: true
    callers: "+15551234567, +15557654321"
```

`any` in a list accepts everyone. An extension that answers by itself never rings
for ordinary calls. `outside_extensions` limits all of this to the extensions it
lists. A caller who isn't accepted is treated as if the extension didn't exist.

- **The gateway answers these calls itself**, also without the menu, because keys
  only come through after that. Your other Google Voice devices stop ringing,
  and Google's voicemail no longer takes the call. If every extension has a
  list, that only happens for callers on a list, and everyone else's call rings
  as usual.
- **Caller ID can be faked.** A list keeps strangers away from Assist, but it is
  no proof of who is calling. Limit what Assist can control if that worries you.
- **To dial an extension straight from your contacts**, save the number with
  pauses and the extension after it, such as `+15551234567,,101`.

The log shows `Outside caller entered 101`. If it says that Google sends no key
presses with a call, callers can't enter an extension on that call, and it
rings the usual phones.

The greeting is cut from Asterisk's English sounds, recorded by Allison Smith
for Digium, under
[CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/).

## Calls from Home Assistant and Jarvis

The Google Voice integration 0.7.0 has an action that calls a number from your
Google Voice number, speaks a message and hangs up:

```yaml
action: google_voice.place_call
data:
  number: "+15551234567"
  message: The garage door is still open.
response_variable: call
```

It is off until you list the numbers it may call in `call_numbers`, or `any`:

```yaml
call_numbers:
  - "+15551234567"
```

| Field        | Meaning                                                      |
|--------------|--------------------------------------------------------------|
| `number`     | Required. `+15551234567` is best; 10 or 11 digits work too.   |
| `message`    | Required. Plain text, up to 2 minutes when spoken.            |
| `tts_entity` | The speech engine, such as `tts.piper`. Home Assistant's default if left out. |
| `language`   | The language to speak, if the engine has several.             |
| `voice`      | One of the engine's voices, by ID, such as `en_US-ryan-high`. The engine's default if left out. Needs the integration 0.8.0. |

If the engine doesn't have the `voice`, the action fails and no call is placed.

There is no caller ID field. Calls go out from your Google Voice number. If they
show up as a private number, update the add-on to 0.5.0 or later, and check that
[`hide_caller_id`](#hide-your-number) is off here and **Anonymous Caller ID** is
off in Google Voice's settings under **Calls**.

The action finishes when the call has ended, which can take a few minutes, and
returns `call_id`, `number`, `status`, `answered`, `duration` (seconds since the
pickup) and `reason`. The event `google_voice_call_ended` has the same data.

| `status`    | Meaning                                                 |
|-------------|---------------------------------------------------------|
| `completed` | Answered, and the whole message was played              |
| `hung_up`   | Answered, but the call ended before the message did     |
| `no_answer` | Nobody answered within 45 seconds                       |
| `busy`      | The line was busy                                       |
| `rejected`  | The other side or Google refused the call               |
| `failed`    | Anything else. `reason` has Asterisk's words for it     |

When no call was placed, the action fails with the reason instead: a number
that is not allowed, a gateway that is not running, or another call that Home
Assistant has in progress. It places one call at a time.

- **Voicemail** counts as answered, because the gateway can't tell it from a
  person. A phone that blocks the call often sends it to voicemail, so
  `completed` does not mean that the phone rang. The message starts after 1.5 seconds of silence, or 20 seconds at the
  latest, so a greeting can finish first. A greeting with a long pause, or one
  longer than that, cuts off the start of the message.
- **One way only.** The gateway doesn't listen to what the other side says.
- **Never called:** emergency, service and other short numbers, premium numbers
  (900 and 976) and numbers outside the US and Canada. Phones signed in to the
  gateway are not limited this way.

The integration and the add-on talk on ports 5091 and 5092, which only this
machine can reach, with a key that the integration makes up and keeps in Home
Assistant's private storage. There is nothing to set up.

## Who is calling

When a call to your Google Voice number comes in, the gateway tells the Google
Voice integration (0.9.0 or later) the caller's number, which extension answers
and when the call ends. The integration's incoming call sensor shows it, so that
Home Assistant and Jarvis can
[announce who is calling](https://github.com/sam3gp8/google-voice-ha#announce-who-is-calling).
There is nothing to set up here.

## Google Voice

`google_voice_mode` picks how the gateway reaches your Google Voice number.

### web (recommended)

The gateway connects the way Google Voice's web app does: SIP over a WebSocket
to `wss://web.voice.telephony.goog/websocket`, with WebRTC audio. Outside
numbers dialed as `5551234567`, `15551234567`, `+15551234567` or `011…` go out
on your Google Voice number, and calls to your number ring `ring_on_incoming`
or get [a menu](#let-outside-callers-enter-an-extension).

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

### Hide your number

Calls out show your Google Voice number. Turn on `hide_caller_id` to make them
show up as a private number instead, both from phones and from
`google_voice.place_call`. Many phones block private callers or send them
straight to voicemail, so some calls will not get through. Texts always show
your number.

### gvsip (old)

Signs in to Google Voice's SIP service the way Obihai devices did, using
Asterisk's built-in Google sign-in. It needs an OAuth refresh token, client ID
and client secret that Google issued for that service. Google asked in 2018
that Asterisk stop using it, and Obihai's Google Voice support ended in 2024,
so it is unlikely to work.
