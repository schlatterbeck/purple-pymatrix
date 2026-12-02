// A matrix-js-sdk client (Rust crypto, the engine of Element Web) driven over stdin/stdout, one JSON
// object per line. It is an independent implementation to test end-to-end encryption and session
// verification against. Commands carry an "id"; the answer is {"id", "ok": true, ...} or {"id", "error"}.
// Everything else it prints is an event: {"event": "...", ...}.
import readline from "node:readline";
import * as sdk from "matrix-js-sdk";

// matrix-js-sdk 45's rust crypto calls Promise.withResolvers (Node 22+); on Node 20 the sync loop aborts
// with "Sync startup aborted with an error: TypeError: Promise.withResolvers is not a function" and never
// reaches SYNCING, so login appeared to hang (seen in the Debian 13 CI container with Node 20.19).
if (typeof Promise.withResolvers !== "function") {
  Promise.withResolvers = function withResolvers() {
    let resolve, reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
  };
}

const PHASES = { 1: "unsent", 2: "requested", 3: "ready", 4: "started", 5: "cancelled", 6: "done" };
const out = (object) => process.stdout.write(JSON.stringify(object) + "\n");

let client = null;
let me = null;
let request = null; // the verification request we are tracking
let sasCallbacks = null;
let started = false;

function emitMessage(event) {
  if (event.getType() !== "m.room.message") return;
  if (event.isDecryptionFailure()) {
    out({ event: "undecryptable", room_id: event.getRoomId(), event_id: event.getId(), sender: event.getSender() });
    return;
  }
  const content = event.getContent();
  out({
    event: "message",
    room_id: event.getRoomId(),
    event_id: event.getId(),
    sender: event.getSender(),
    msgtype: content.msgtype,
    body: content.body,
    formatted_body: content.formatted_body,
    encrypted: event.isEncrypted(),
  });
}

function attachVerifier(verifier) {
  verifier.on("show_sas", (callbacks) => {
    sasCallbacks = callbacks;
    out({ event: "sas", emoji: callbacks.sas.emoji, decimal: callbacks.sas.decimal });
  });
  verifier.on("cancel", (e) => out({ event: "verification_cancelled", message: String(e?.message ?? e) }));
  verifier.verify().then(
    () => out({ event: "verification_verified" }),
    (e) => out({ event: "verification_failed", message: String(e?.message ?? e) }),
  );
}

function track(req) {
  request = req;
  started = false;
  let attached = false;
  const onChange = async () => {
    out({ event: "verification_phase", phase: PHASES[req.phase], by_me: req.initiatedByMe, other_device: req.otherDeviceId });
    if (req.phase === 3 && req.initiatedByMe && !started) {
      started = true;
      attached = true;
      attachVerifier(await req.startVerification("m.sas.v1"));
    } else if (req.phase === 4 && req.verifier && !attached) {
      attached = true;
      attachVerifier(req.verifier);
    }
  };
  req.on("change", onChange);
  onChange();
}

const commands = {
  async login({ homeserver, user, password, device_name, cross_signing }) {
    const bare = sdk.createClient({ baseUrl: homeserver });
    const res = await bare.loginRequest({
      type: "m.login.password",
      identifier: { type: "m.id.user", user },
      password,
      initial_device_display_name: device_name ?? "js peer",
    });
    me = res.user_id;
    client = sdk.createClient({ baseUrl: homeserver, userId: res.user_id, deviceId: res.device_id, accessToken: res.access_token });
    await client.initRustCrypto({ useIndexedDB: false });
    client.on("Room.timeline", (event) => {
      if (!event.isEncrypted()) emitMessage(event);
    });
    client.on("Event.decrypted", emitMessage);
    client.on("RoomMember.membership", (event, member) => {
      if (member.userId === me && member.membership === "invite") {
        out({ event: "invite", room_id: event.getRoomId(), sender: event.getSender(), is_direct: event.getContent().is_direct === true });
      }
    });
    client.on("crypto.verificationRequestReceived", (req) => {
      out({ event: "verification_request", other_user: req.otherUserId, other_device: req.otherDeviceId });
      track(req);
    });
    const synced = new Promise((resolve) => {
      client.on("sync", (state) => state === "SYNCING" && resolve());
    });
    await client.startClient({ initialSyncLimit: 20 });
    await synced;
    if (cross_signing) {
      await client.getCrypto().bootstrapCrossSigning({
        authUploadDeviceSigningKeys: async (makeRequest) => {
          await makeRequest({ type: "m.login.password", identifier: { type: "m.id.user", user: me }, password });
        },
      });
    }
    return { user_id: res.user_id, device_id: res.device_id };
  },
  async create_room({ invite = [], encrypted = false, is_direct = false, name }) {
    const initial_state = encrypted
      ? [{ type: "m.room.encryption", state_key: "", content: { algorithm: "m.megolm.v1.aes-sha2" } }]
      : [];
    const { room_id } = await client.createRoom({ invite, is_direct, name, initial_state, preset: "private_chat" });
    return { room_id };
  },
  async join({ room_id }) {
    await client.joinRoom(room_id);
    return {};
  },
  async send({ room_id, body }) {
    const { event_id } = await client.sendTextMessage(room_id, body);
    return { event_id };
  },
  async request_verification({ device_id }) {
    const crypto = client.getCrypto();
    let awaitIt = null;
    if (device_id) {
      // The device may not be in the downloaded device list yet (slow CI machines, Node 20): asking to verify
      // an unknown device throws "Not a known device". Download the list again until it shows up.
      let devices = await crypto.getUserDeviceInfo([me]);
      for (let i = 0; i < 60 && !devices.get(me)?.get(device_id); i++) {
        await new Promise((resolve) => setTimeout(resolve, 500));
        devices = await crypto.getUserDeviceInfo([me], true);
      }
      if (!devices.get(me)?.get(device_id)) throw new Error(`device ${device_id} never appeared in the device list`);
      awaitIt = crypto.requestDeviceVerification(me, device_id);
    } else {
      awaitIt = crypto.requestOwnUserVerification();
    }
    track(await awaitIt);
    return {};
  },
  async accept_verification() {
    await request.accept();
    return {};
  },
  async confirm_sas() {
    await sasCallbacks.confirm();
    return {};
  },
  async mismatch_sas() {
    sasCallbacks.mismatch();
    return {};
  },
  async device_trust({ device_id }) {
    const status = await client.getCrypto().getDeviceVerificationStatus(me, device_id);
    return { verified: status?.isVerified() ?? false, cross_signed: status?.crossSigningVerified ?? false };
  },
  async quit() {
    client?.stopClient();
    setImmediate(() => process.exit(0));
    return {};
  },
};

const lines = readline.createInterface({ input: process.stdin });
lines.on("line", async (line) => {
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    return;
  }
  try {
    out({ id: message.id, ok: true, ...(await commands[message.cmd](message)) });
  } catch (e) {
    out({ id: message.id, error: String(e?.stack ?? e) });
  }
});
lines.on("close", () => process.exit(0));
out({ event: "started" });
