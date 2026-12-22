// Waits for the oauth_token cookie of a sign-in that Home Assistant started.

const FRAGMENT = "google_voice_ha"; // EXTENSION_FRAGMENT in const.py
const MAX_AGE = 30 * 60 * 1000;

function callbackFrom(url) {
  try {
    const target = new URL(new URLSearchParams(new URL(url).hash.slice(1)).get(FRAGMENT));
    const valid =
      ["http:", "https:"].includes(target.protocol) &&
      /^\/api\/google_voice\/sign_in\/\w+$/.test(target.pathname);
    return valid ? target.origin + target.pathname : null;
  } catch {
    return null;
  }
}

chrome.webNavigation.onBeforeNavigate.addListener(
  async ({ url, tabId, frameId }) => {
    const callback = frameId === 0 && callbackFrom(url);
    if (callback) {
      await chrome.storage.session.set({ pending: { callback, tabId, started: Date.now() } });
    }
  },
  { url: [{ hostEquals: "accounts.google.com", pathEquals: "/EmbeddedSetup" }] },
);

chrome.cookies.onChanged.addListener(async ({ cookie, removed }) => {
  if (removed || cookie.name !== "oauth_token" || !cookie.value) return;
  const { pending } = await chrome.storage.session.get("pending");
  if (!pending || pending.token || Date.now() - pending.started > MAX_AGE) return;
  await chrome.storage.session.set({ pending: { ...pending, token: cookie.value } });
  const page = { url: chrome.runtime.getURL("confirm.html") };
  try {
    await chrome.tabs.update(pending.tabId, page);
  } catch {
    await chrome.tabs.create(page); // the sign-in tab was closed
  }
});
