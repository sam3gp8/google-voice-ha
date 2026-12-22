// Waits for the oauth_token cookie of a sign-in that Home Assistant started.
//
// The cookie is polled for. Change events are not delivered when Google sets it
// for all of google.com, because the extension only has access to accounts.

const FRAGMENT = "google_voice_ha"; // EXTENSION_FRAGMENT in const.py
const MAX_AGE = 30 * 60 * 1000;
let polling = false;

function callbackFrom(url) {
  try {
    const target = new URL(new URLSearchParams(new URL(url).hash.slice(1)).get(FRAGMENT));
    const valid =
      new URL(url).pathname === "/EmbeddedSetup" &&
      ["http:", "https:"].includes(target.protocol) &&
      /^\/api\/google_voice\/sign_in\/\w+$/.test(target.pathname);
    return valid ? target.origin + target.pathname : null;
  } catch {
    return null;
  }
}

async function readTokens() {
  const query = { url: "https://accounts.google.com/", name: "oauth_token" };
  const cookies = [
    await chrome.cookies.get(query), // the only call that returns google.com cookies
    ...(await chrome.cookies.getAll({ ...query, partitionKey: {} })), // partitioned ones
  ];
  return cookies.map((cookie) => cookie?.value).filter(Boolean);
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    while (true) {
      // Calling the cookies API each second also keeps this worker running.
      const { pending } = await chrome.storage.session.get("pending");
      if (!pending || pending.token || Date.now() - pending.started > MAX_AGE) return;
      const token = (await readTokens()).find((value) => !pending.old.includes(value));
      if (token) {
        await chrome.storage.session.set({ pending: { ...pending, token } });
        const page = { url: chrome.runtime.getURL("confirm.html") };
        try {
          await chrome.tabs.update(pending.tabId, page);
        } catch {
          await chrome.tabs.create(page); // the sign-in tab was closed
        }
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  } finally {
    polling = false;
  }
}

chrome.webNavigation.onBeforeNavigate.addListener(
  async ({ url, tabId, frameId }) => {
    const callback = frameId === 0 && callbackFrom(url);
    if (callback) {
      // A token left over from an earlier try is already used up.
      const old = await readTokens();
      await chrome.storage.session.set({ pending: { callback, tabId, old, started: Date.now() } });
    }
    poll(); // also picks up again if the browser stopped this worker
  },
  { url: [{ hostEquals: "accounts.google.com" }] },
);
