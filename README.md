# Google Voice for Home Assistant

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
choose **Sign in with Google** and follow the steps. You do not need an Android
ID.

## Use

- `notify.google_voice`: set `target` to one or more numbers such as
  `+15551234567`, or `data.thread_id` to reply to a conversation.
- `google_voice.send_sms`: takes `message` and either `recipient` or `thread_id`.
- Two sensors show the number of unread conversations and the latest message.
  The latest message sensor has the `thread_id` as an attribute.

The inbox is read once a minute. Calls are not supported.

## Tests

    pip install pytest-homeassistant-custom-component gpsoauth
    pytest
