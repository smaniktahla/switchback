import {ConnectionState, Room, RoomEvent, Track} from "livekit-client";

const $ = id => document.getElementById(id);
const join = $("join");
const call = $("call");
const microphone = $("microphone");
const audio = $("audio");
let room;

function status(message) {
  $("status").textContent = message;
}

function renderParticipants(activeRoom) {
  const names = [activeRoom.localParticipant, ...activeRoom.remoteParticipants.values()];
  $("participants").replaceChildren(...names.map(participant => {
    const item = document.createElement("li");
    item.textContent = participant.name;
    return item;
  }));
}

function resetCall(activeRoom, message) {
  if (room !== activeRoom) return;
  room = null;
  join.hidden = false;
  call.hidden = true;
  audio.hidden = true;
  microphone.textContent = "Turn mic on";
  $("tracks").replaceChildren();
  status(message);
}

join.onsubmit = async event => {
  event.preventDefault();
  if (room) return;
  const button = $("join-button");
  button.disabled = true;
  status("Joining…");
  const activeRoom = new Room();
  room = activeRoom;
  activeRoom
    .on(RoomEvent.TrackSubscribed, track => {
      if (room === activeRoom && track.kind === Track.Kind.Audio) $("tracks").append(track.attach());
    })
    .on(RoomEvent.TrackUnsubscribed, track => track.detach().forEach(element => element.remove()))
    .on(RoomEvent.ParticipantConnected, () => renderParticipants(activeRoom))
    .on(RoomEvent.ParticipantDisconnected, () => renderParticipants(activeRoom))
    .on(RoomEvent.AudioPlaybackStatusChanged, () => { audio.hidden = activeRoom.canPlaybackAudio; })
    .on(RoomEvent.Reconnecting, () => { microphone.disabled = true; status("Reconnecting…"); })
    .on(RoomEvent.Reconnected, () => {
      microphone.disabled = false;
      status(activeRoom.localParticipant.isMicrophoneEnabled ? "Back in the call. Mic is on." : "Back in the call. Mic is off.");
    })
    .on(RoomEvent.Disconnected, () => resetCall(activeRoom, "Call disconnected. Join again to reconnect."));

  try {
    const response = await fetch("/join", {
      method: "POST",
      headers: {
        "X-Voice-Lab-Name": encodeURIComponent($("name").value),
        "X-Voice-Lab-Code": $("code").value,
      },
    });
    const credentials = await response.json();
    if (!response.ok) throw new Error(credentials.error);
    await activeRoom.connect(credentials.url, credentials.token);
    if (room !== activeRoom) return;
    join.hidden = true;
    call.hidden = false;
    audio.hidden = activeRoom.canPlaybackAudio;
    microphone.disabled = false;
    renderParticipants(activeRoom);
    status("In the call. Mic is off.");
  } catch (error) {
    resetCall(activeRoom, error.message || "Couldn't join the call.");
    await activeRoom.disconnect();
  } finally {
    button.disabled = false;
  }
};

microphone.onclick = async () => {
  const activeRoom = room;
  if (!activeRoom) return;
  microphone.disabled = true;
  try {
    const turnOn = !activeRoom.localParticipant.isMicrophoneEnabled;
    await activeRoom.localParticipant.setMicrophoneEnabled(turnOn);
    if (room === activeRoom) {
      microphone.textContent = turnOn ? "Mute mic" : "Turn mic on";
      status(turnOn ? "Mic is on." : "Mic is off.");
    }
  } catch {
    if (room === activeRoom) status("Couldn't use the microphone. Check browser permissions and headset connection.");
  } finally {
    if (room === activeRoom) microphone.disabled = activeRoom.state === ConnectionState.Reconnecting;
  }
};

audio.onclick = async () => {
  try { await room?.startAudio(); } catch { status("Couldn't start speaker audio."); }
};

$("leave").onclick = async () => {
  const activeRoom = room;
  if (!activeRoom) return;
  resetCall(activeRoom, "You left the call.");
  await activeRoom.disconnect();
};
