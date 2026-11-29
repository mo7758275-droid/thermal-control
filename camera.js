/* Camera preview only. No camera data leaves the browser. */
(() => {
  'use strict';
  const video = document.getElementById('gaugeVideo');
  const placeholder = document.getElementById('cameraPlaceholder');
  const select = document.getElementById('cameraSelect');
  const start = document.getElementById('cameraStart');
  const stop = document.getElementById('cameraStop');
  const status = document.getElementById('cameraStatus');
  const message = document.getElementById('cameraMessage');
  const media = navigator.mediaDevices;
  let stream = null;
  let generation = 0;
  let busy = false;

  function showState(kind, label, detail) {
    status.dataset.status = kind;
    status.textContent = label;
    message.textContent = detail;
  }
  function syncControls() {
    start.disabled = busy || !!stream || !media?.getUserMedia;
    stop.disabled = !busy && !stream;
    select.disabled = busy || !!stream;
  }
  function releaseStream() {
    const old = stream;
    stream = null;
    if (old) old.getTracks().forEach(track => track.stop());
    video.pause();
    video.srcObject = null;
    video.hidden = true;
    placeholder.hidden = false;
  }
  function stopCamera(detail = 'Camera stopped. Press Start Camera to restart.') {
    generation++;
    busy = false;
    releaseStream();
    showState('idle', 'Camera off', detail);
    syncControls();
  }
  async function listCameras(preferred = select.value) {
    if (!media?.enumerateDevices) return;
    try {
      const devices = (await media.enumerateDevices()).filter(d => d.kind === 'videoinput');
      const options = [new Option('Default camera', '')];
      devices.forEach((device, i) => {
        if (device.deviceId) options.push(new Option(device.label || `Camera ${i + 1}`, device.deviceId));
      });
      select.replaceChildren(...options);
      if (options.some(o => o.value === preferred)) select.value = preferred;
    } catch { /* permission and availability are checked on Start */ }
  }
  async function startCamera() {
    if (busy || stream || !media?.getUserMedia) return;
    const gen = ++generation;
    busy = true;
    const deviceId = select.value;
    syncControls();
    showState('loading', 'Starting…', 'Allow camera access in your browser if prompted.');
    try {
      const input = { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 25, max: 30 } };
      if (deviceId) input.deviceId = { exact: deviceId };
      const next = await media.getUserMedia({ video: input, audio: false });
      if (gen !== generation) { next.getTracks().forEach(t => t.stop()); return; }
      stream = next;
      video.srcObject = stream;
      video.hidden = false;
      placeholder.hidden = true;
      const track = stream.getVideoTracks()[0];
      track.addEventListener('ended', () => {
        if (gen === generation) stopCamera('Camera disconnected. Reconnect it and start again.');
      });
      await video.play();
      if (gen !== generation) return;
      const settings = track.getSettings();
      const dimensions = settings.width && settings.height ? ` · ${settings.width} × ${settings.height}` : '';
      showState('live', 'Live', (track.label || 'Camera connected') + dimensions);
      await listCameras(settings.deviceId || deviceId);
    } catch (err) {
      if (gen !== generation) return;
      releaseStream();
      const hints = {
        NotAllowedError: 'Camera permission denied. Allow camera access in the site settings and retry.',
        NotFoundError: 'No camera found. Plug in a webcam and retry.',
        NotReadableError: 'Camera is unavailable or busy. Close other camera apps (including Python/OpenCV), then retry.',
        OverconstrainedError: 'Selected camera is unavailable. Choose Default camera and retry.',
        AbortError: 'Camera failed to start. Reconnect the camera and retry.'
      };
      showState('error', 'Camera error', hints[err.name] || ('Could not start camera: ' + err.message));
    } finally {
      if (gen === generation) { busy = false; syncControls(); }
    }
  }
  start.addEventListener('click', startCamera);
  stop.addEventListener('click', () => stopCamera());
  window.addEventListener('pagehide', () => stopCamera());
  if (media?.getUserMedia) {
    listCameras();
    media.addEventListener?.('devicechange', () => { if (!busy && !stream) listCameras(); });
  } else {
    showState('error', 'Unavailable', 'Open this dashboard in Chrome or Edge at http://127.0.0.1:8000 or on HTTPS to use the camera.');
  }
  syncControls();
})();
