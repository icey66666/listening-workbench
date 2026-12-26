// Loaded inside the opaque iframe only. The parent owns playback and persistence.
(() => {
  let port, render;
  const send = (type, value) => port?.postMessage({ type, value });
  window.workbench = Object.freeze({
    onView(fn) {
      render = fn;
    },
    play(id) {
      send('play', id);
    },
    saveDraft(values) {
      send('draft', values);
    },
    submit(values) {
      send('submit', values);
    },
  });
  window.addEventListener('message', (event) => {
    if (port || event.source !== parent || event.data !== 'workbench:init' || !event.ports[0]) return;
    port = event.ports[0];
    port.onmessage = ({ data }) => render?.(data);
    new ResizeObserver(() => send('height', document.body.offsetHeight + 10)).observe(document.body);
  });
})();
