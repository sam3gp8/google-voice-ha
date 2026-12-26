# Google Voice for Home Assistant

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-sam3gp8-FFDD00?logo=buymeacoffee&logoColor=black)](https://www.buymeacoffee.com/sam3gp8)

Send texts from a Google Voice number and see the inbox in Home Assistant. It
uses Google's private API, so it can stop working at any time, and Google may
restrict an account that uses it. A separate Google account is safest.

## Install

In the Home Assistant Marketplace, choose **Add from a GitHub link**, enter
`https://github.com/sam3gp8/google-voice-ha` and install Google Voice. HACS
works too, as a custom repository of type Integration. To install by hand, copy
`custom_components/google_voice` into the `custom_components` folder of your
configuration. Restart Home Assistant if it asks, or after installing by hand.

Then go to **Settings > Devices & services > Add integration > Google Voice**,
choose **Sign in with Google, using the browser extension** and follow the
steps. You do not need an Android ID.

## Browser extension

Google hands over the sign-in as a cookie that only the browser can read. The
extension in `browser_extension` passes it to Home Assistant. Without it, choose
**copying the cookie myself** during setup.

1. [Download this repository](https://github.com/sam3gp8/google-voice-ha/archive/refs/heads/main.zip)
   and unzip it.
2. Open `chrome://extensions` (`edge://extensions` in Edge) and turn on
   **Developer mode**.
3. Choose **Load unpacked** and pick the `browser_extension` folder.

The extension only acts on a sign-in that was started from Home Assistant, and
shows the address before it sends anything. It can read cookies for
accounts.google.com, so remove it once you are signed in.

## Use

- `notify.google_voice`: set `target` to one or more numbers such as
  `+15551234567`, or `data.thread_id` to reply to a conversation.
- `google_voice.send_sms`: takes `message` and either `recipient` or `thread_id`.
- Two sensors show the number of unread conversations and the latest message.
  The latest message sensor has the `thread_id` as an attribute, and
  `message_event`, the name of the event below. Jarvis reads `message_event` to
  know that it should use the event and not the sensor.

- The `google_voice_message_received` event fires once for each new incoming
  text, with `sender`, `text`, `thread_id`, `message_id`, `timestamp`, `read`
  and `entry_id`. Use it instead of the latest message sensor to act on texts:
  the sensor only shows the newest one. Texts that arrive while Home Assistant
  is restarting are not reported.

The inbox is read once a minute.

## Calls (experimental)

Calls go through the [SIP gateway add-on](sip_gateway/DOCS.md), a SIP server
for phones, Jarvis and Home Assistant's VoIP integration. Its `web` mode
reaches Google Voice the way the web app does, with a sign-in for calls that
this integration renews every day.

- `sensor.google_voice_incoming_call` shows who is calling, see
  [Announce who is calling](#announce-who-is-calling).
- `google_voice.place_call` calls a `number` and speaks a `message`, then
  returns how the call went. The add-on's `call_numbers` option lists the
  numbers it may call, and is empty at first. See
  [Calls from Home Assistant and Jarvis](sip_gateway/DOCS.md#calls-from-home-assistant-and-jarvis).
- `google_voice.probe_calling`, a read-only action that asks Google how it
  offers calling to your account and shows the reply with secrets hidden. Run
  it from **Developer tools > Actions**. It places no call.

## Announce who is calling

With the [SIP gateway add-on](sip_gateway/DOCS.md) 0.7.0 or later connected to
Google Voice, `sensor.google_voice_incoming_call` is `ringing`, `answered` or
`idle`. It is unavailable while the add-on is not running. Its attributes keep
the last caller after the call:

| Attribute     | Meaning                                                       |
|---------------|---------------------------------------------------------------|
| `caller`      | Who to announce: the name, else the number as `555-123-4567`, else `Unknown caller` |
| `number`      | The number as `+15551234567`, or empty if the caller hides it  |
| `name`        | The name, or empty if there is none                           |
| `answered_by` | The extension that answered, or `home-assistant`              |
| `call_id`     | Different for each call                                       |
| `call_event`  | The name of the event below                                   |

To hear names, open the integration's **Configure** and add people as
`Mom: +15551234567`. Without an entry there, the name is the one Google sends
with the call, if any.

The `google_voice_incoming_call` event fires once for each new call, with
`caller`, `number`, `name` and `call_id`. It suits announcements best, because
it also covers a second call that comes in during another:

```yaml
triggers:
  - trigger: event
    event_type: google_voice_incoming_call
actions:
  - action: tts.speak
    target:
      entity_id: tts.piper
    data:
      media_player_entity_id: media_player.kitchen
      message: "Call from {{ trigger.event.data.caller }}"
```

A call that you answer on another device, such as your cell phone, goes from
`ringing` to `idle` with `answered_by` empty, the same as a missed call.

## Icon

Home Assistant 2026.3 and later shows the Google Voice icon from
`custom_components/google_voice/brand`. Older versions show a placeholder.

## Tests

    pip install pytest-homeassistant-custom-component gpsoauth
    pytest
    pytest sip_gateway   # the add-on; also places test calls if Asterisk is installed

## Releases

Merging to `main` publishes a release when `version` in `manifest.json` has no
release yet. The notes come from the `## [version]` section of `CHANGELOG.md`,
and the release fails if there is none.

## Support

If this integration is useful to you, you can
[buy me a coffee](https://www.buymeacoffee.com/sam3gp8).
