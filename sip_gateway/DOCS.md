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

`google_voice_mode: gvsip` signs in to Google Voice's SIP service the way
Obihai devices did, using Asterisk's built-in Google sign-in. Outside numbers
dialed as `5551234567`, `15551234567`, `+15551234567` or `011…` then go out on
your Google Voice number, and calls to your number ring `ring_on_incoming`.

This is unlikely to work today:

- Google asked in 2018 that Asterisk stop using this service, and Obihai's
  Google Voice support ended in 2024.
- It needs an OAuth refresh token, client ID and client secret that Google
  issued for this service. Google Voice's normal sign-in does not give you one.

If Google refuses, the log shows the registration as rejected, and nothing
else is affected. Calls between extensions keep working.

The Google Voice integration has a read-only action, **Google Voice: Check
calling**, that asks Google how it offers calling to your account today. Its
answer is what a working trunk will be built on.
