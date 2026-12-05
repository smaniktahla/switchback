# RideTribe Voice Lab

An isolated LiveKit room for stationary headset tests. Participants join listen-only and explicitly turn on the mic. The room code issues a five-minute token scoped to this room with microphone publish permission. This lab does not use rider accounts or ride membership.

## Run locally

Requires Docker Compose, Node 22+, and OpenSSL. From this directory:

```sh
umask 077
printf 'LIVEKIT_API_KEY=ridetribe-lab\nLIVEKIT_API_SECRET=%s\nVOICE_LAB_CODE=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" > .env
npm ci
npm run build
docker compose up -d
npm start
```

Open `http://localhost:17890` in two browsers. Read the room code from the protected `.env` file. Use a different display name in each browser and join the call. Test microphone permission, two-way audio, mute, and leave.

## Test on two phones

Keep the room private, and put the lab and LiveKit signaling ports (17890 and 17880) behind trusted HTTPS and WSS endpoints reachable by the phones. Set `LIVEKIT_URL` to the WSS endpoint and `VOICE_LAB_NODE_IP` to the host's media address on the test network. Allow WebRTC media to reach UDP 17882 or TCP 17881 on that network. A signaling-only proxy does not carry the media traffic.

Start on the same network with both helmets connected while stationary. Test two-way audio, mic selection, screen lock, switching to navigation, and a network interruption. Test cellular handoff after provisioning media reachable from both networks, for example through TURN. Record the browser, OS, and headset model with the results.
