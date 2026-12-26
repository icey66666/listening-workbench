// Each mounted page has a fresh channel. Never forward URLs, cookies or session tokens.
window.mountCustom = ({ container, slug, view, onDraft, onPlay, onSubmit }) => {
  const frame = document.createElement('iframe');
  frame.title = '自定义作答区';
  frame.sandbox = 'allow-scripts';
  frame.referrerPolicy = 'no-referrer';
  frame.style.cssText = 'display:block;width:100%;height:210px;border:0';
  const { port1, port2 } = new MessageChannel();
  let active = true,
    connected = false,
    current = view;
  function send() {
    if (!active || !connected) return;
    const { tracks, step, heard, locked, draft, ready } = current;
    port1.postMessage({
      tracks: tracks.map(({ id, role, label, duration }) => ({ id, role, label, duration })),
      step,
      heard,
      locked,
      draft,
      ready,
    });
  }
  function destroy() {
    active = false;
    port1.close();
    port2.close();
    frame.remove();
  }
  port1.onmessage = ({ data }) => {
    if (!active || !data || typeof data !== 'object') return;
    if (data.type === 'height' && Number.isFinite(data.value)) {
      frame.style.height = Math.min(1400, Math.max(100, data.value)) + 'px';
    } else if (data.type === 'play' && current.tracks.some((t) => t.id === data.value)) {
      onPlay(data.value);
    } else if (current.ready && ['draft', 'submit'].includes(data.type)) {
      const values = data.value;
      if (!values || Object.getPrototypeOf(values) !== Object.prototype) return;
      if (!Object.keys(values).every((k) => current.step.fields.some((f) => f.id === k))) return;
      try {
        if (JSON.stringify(values).length > 128 * 1024) return;
      } catch {
        return;
      }
      if (data.type === 'draft') onDraft(values);
      else onSubmit(values);
    }
  };
  frame.onload = () => {
    if (!active) return;
    if (connected) {
      destroy();
      container.textContent = '评测页发生导航，已停止与其通信。请重新打开任务。';
      return;
    }
    connected = true;
    // The sandbox has an opaque origin. Only transfer the port to this exact frame.
    frame.contentWindow.postMessage('workbench:init', '*', [port2]);
    send();
  };
  frame.src = '/api/projects/' + encodeURIComponent(slug) + '/frame';
  container.replaceChildren(frame);
  return {
    destroy,
    update(next) {
      current = next;
      send();
    },
  };
};
