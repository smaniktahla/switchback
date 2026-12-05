import {ConnectionState, Room, RoomEvent, Track} from "livekit-client";

export function createRideCall({title, tracks, update}) {
  const room = new Room();
  const call = {
    title,
    get state() { return room.state; },
    get muted() { return !room.localParticipant.isMicrophoneEnabled; },
    get needsSpeakerAction() { return !room.canPlaybackAudio; },
    get participants() {
      return [room.localParticipant, ...room.remoteParticipants.values()].map(rider => rider.name);
    },
    connect: ({url, token}) => room.connect(url, token),
    disconnect: () => room.disconnect(),
    startAudio: () => room.startAudio(),
    async toggleMicrophone() {
      if (room.state !== ConnectionState.Connected) return;
      await room.localParticipant.setMicrophoneEnabled(call.muted);
    },
  };

  room
    .on(RoomEvent.TrackSubscribed, track => {
      if (track.kind === Track.Kind.Audio) tracks.append(track.attach());
    })
    .on(RoomEvent.TrackUnsubscribed, track => track.detach().forEach(element => element.remove()))
    .on(RoomEvent.ConnectionStateChanged, () => update(call))
    .on(RoomEvent.ParticipantConnected, () => update(call))
    .on(RoomEvent.ParticipantDisconnected, () => update(call))
    .on(RoomEvent.TrackMuted, () => update(call))
    .on(RoomEvent.TrackUnmuted, () => update(call))
    .on(RoomEvent.LocalTrackPublished, () => update(call))
    .on(RoomEvent.AudioPlaybackStatusChanged, () => update(call));
  return call;
}
