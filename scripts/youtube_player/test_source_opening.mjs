import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../../YouTube中文配音扩展/source_opening.js', import.meta.url), 'utf8');

test('the page keeps a growing English audio prefix through the next two source windows', () => {
  let end = 0;
  const listeners = new Map();
  class MediaSource {
    addSourceBuffer() {
      return {appendBuffer() {}, timestampOffset: 0, buffered: {length: 1, start: () => 0, end: () => end}};
    }
  }
  class PageURL extends URL { static createObjectURL() { return 'blob:test'; } }
  const id = 'exampleID01';
  const player = {
    getAudioTrack: () => ({id: 'en;' + btoa('\x05acont\x12\x08original\x04lang\x12\x02en')}),
    getPlayerResponse: () => ({videoDetails: {lengthSeconds: 90, videoId: id}, playabilityStatus: {status:'OK'}}),
    classList: {contains: () => false}, querySelector: () => ({currentSrc: 'blob:test'})
  };
  const window = {MediaSource, addEventListener: (type, listener) => listeners.set(type, listener)};
  const location = new URL('https://www.youtube.com/watch?v=' + id);
  vm.runInNewContext(source, {window, MediaSource, URL: PageURL, document: {querySelector: () => player, addEventListener() {}},
    location, addEventListener() {}, Uint8Array, ArrayBuffer, atob, btoa, performance});
  listeners.get('message')({source:window, origin:location.origin, data:{type:'local-dub-source-power',enabled:true}});
  const media = new MediaSource();
  PageURL.createObjectURL(media);
  const buffer = media.addSourceBuffer('audio/webm; codecs=opus');
  buffer.appendBuffer(Uint8Array.of(0x1a, 0x45, 0xdf, 0xa3));
  for (const seconds of [5.5, 7.5, 11.25, 17.25]) {
    end = seconds;
    buffer.appendBuffer(Uint8Array.of(0));
    const packet = window.__localDubOpening(id, seconds);
    assert.equal(packet.through, seconds);
    assert.equal(packet.complete, seconds === 17.25);
  }
  assert.equal(window.__localDubOpening(id, 3.5), null);
});
