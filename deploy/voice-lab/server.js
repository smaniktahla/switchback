import {randomUUID, timingSafeEqual} from "node:crypto";
import {readFile} from "node:fs/promises";
import {createServer} from "node:http";
import {AccessToken, TrackSource} from "livekit-server-sdk";

const {
  LIVEKIT_API_KEY: key,
  LIVEKIT_API_SECRET: secret,
  LIVEKIT_URL: liveKitUrl = "ws://localhost:17880",
  VOICE_LAB_CODE: code,
  VOICE_LAB_PORT: port = "17890",
} = process.env;

if (!key || !secret || secret.length < 32 || !code || code.length < 24) {
  throw new Error("Set LIVEKIT_API_KEY, LIVEKIT_API_SECRET (32+ characters), and VOICE_LAB_CODE (24+ characters).");
}

const assets = new Map([
  ["/", {path: "./index.html", type: "text/html; charset=utf-8"}],
  ["/voice.js", {path: "./dist/voice.js", type: "text/javascript; charset=utf-8"}],
]);

function sendJson(response, status, body) {
  response.writeHead(status, {"Content-Type": "application/json"});
  response.end(JSON.stringify(body));
}

async function issueToken(request, response) {
  const providedCode = Buffer.from(request.headers["x-voice-lab-code"] || "");
  const expectedCode = Buffer.from(code);
  if (providedCode.length !== expectedCode.length || !timingSafeEqual(providedCode, expectedCode)) {
    return sendJson(response, 403, {error: "The room code is incorrect."});
  }
  let name;
  try {
    name = decodeURIComponent(request.headers["x-voice-lab-name"] || "").trim();
  } catch {
    return sendJson(response, 400, {error: "Invalid display name."});
  }
  if (!name || name.length > 40) return sendJson(response, 400, {error: "Enter a name up to 40 characters."});

  const token = new AccessToken(key, secret, {identity: randomUUID(), name, ttl: "5m"});
  token.addGrant({
    room: "ridetribe-helmet-test", roomJoin: true, canSubscribe: true, canPublish: true,
    canPublishSources: [TrackSource.MICROPHONE], canPublishData: false,
  });
  sendJson(response, 200, {url: liveKitUrl, token: await token.toJwt()});
}

createServer(async (request, response) => {
  response.setHeader("Cache-Control", "no-store");
  response.setHeader("X-Content-Type-Options", "nosniff");
  response.setHeader("Permissions-Policy", "microphone=(self), camera=()");
  try {
    if (request.method === "POST" && request.url === "/join") return await issueToken(request, response);
    const asset = request.method === "GET" && assets.get(request.url);
    if (!asset) return sendJson(response, 404, {error: "Not found."});
    const content = await readFile(new URL(asset.path, import.meta.url));
    response.writeHead(200, {"Content-Type": asset.type});
    response.end(content);
  } catch {
    sendJson(response, 500, {error: "The voice lab could not load this request."});
  }
}).listen(Number(port), "127.0.0.1", () => console.log(`Voice lab listening on http://localhost:${port}`));
