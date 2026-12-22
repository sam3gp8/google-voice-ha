const show = (id) => {
  for (const name of ["ready", "nothing"]) {
    document.getElementById(name).hidden = name !== id;
  }
};

const { pending } = await chrome.storage.session.get("pending");
// Read once: a sign-in is either sent or dropped.
await chrome.storage.session.remove("pending");

if (pending?.token) {
  const form = document.getElementById("form");
  form.action = pending.callback;
  form.elements.oauth_token.value = pending.token;
  document.getElementById("target").textContent = new URL(pending.callback).origin;
  document.getElementById("cancel").addEventListener("click", () => {
    form.elements.oauth_token.value = "";
    show("nothing");
  });
  show("ready");
} else {
  show("nothing");
}
