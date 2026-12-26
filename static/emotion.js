'use strict';
// The workbench owns sessions, review revisions, drafts and timing. This view
// keeps the original pack's labels and rating keys throughout the review.
window.createEmotionForm = function ({
  state,
  api,
  el,
  button,
  transition,
  move,
  markChanged,
  flushSave,
  openTask,
  resume,
  notice,
  fail,
  onPlay,
  onPause,
  canWrite,
}) {
  const $ = (id) => document.getElementById(id);
  const choices = [
    ['A', '候选 A 更接近'],
    ['B', '候选 B 更接近'],
    ['tie', '难以区分'],
  ];
  const categories = [
    ['Neutral', '中性 Neutral'],
    ['Happy', '开心 Happy'],
    ['Sad', '悲伤 Sad'],
    ['Angry', '生气 Angry'],
    ['Surprise', '惊讶 Surprise'],
    ['Fear', '恐惧 Fear'],
    ['Disgust', '厌恶 Disgust'],
    ['Unsure', '无法判断'],
  ];
  const intensities = [
    ['low', '低'],
    ['mid', '中'],
    ['high', '高'],
  ];
  const trackNames = { ref: '参考', A: '候选 A', B: '候选 B', clip: '评测音频' };
  const part = () => Number(state.task?.emotion_part);
  const active = () => state.task?.region === 'emotion';
  const listener = () => state.session?.role === 'listener';
  const locked = () =>
    state.sessionInvalid ||
    !canWrite() ||
    state.task?.status !== 'published' ||
    (part() === 1 && state.task.part1_locked);
  let tracks = new Map(),
    lastTrack = null,
    currentDescription = 0,
    committing = false;
  function emptyPayload() {
    return part() === 1
      ? { heard: { ref: false, A: false, B: false }, choice: '' }
      : { heard: false, category: '', intensity: '', issue: false, confirmed: false, desc: {}, comment: '' };
  }
  function heard(key) {
    return part() === 1 ? !!state.payload.heard?.[key] : !!state.payload.heard;
  }
  function hasListenedToTrack(player) {
    const spans = player.played,
      duration = player.duration;
    if (!Number.isFinite(duration) || duration <= 0 || !spans.length) return false;
    const tolerance = Math.min(0.12, duration * 0.025);
    let reached = 0;
    for (let index = 0; index < spans.length; index++) {
      if (spans.start(index) > reached + tolerance) return false;
      reached = Math.max(reached, spans.end(index));
    }
    return reached >= duration - tolerance;
  }
  function change(changes) {
    if (state.busy || state.sessionInvalid || locked() || committing) return;
    Object.assign(state.payload, changes);
    markChanged();
    if (!Object.hasOwn(changes, 'comment')) refresh();
  }
  function pause() {
    for (const { player } of tracks.values()) player.pause();
  }
  function isPlaying() {
    return Array.from(tracks.values()).some(({ player }) => !player.paused && !player.ended);
  }
  function clearTracks() {
    const old = tracks;
    tracks = new Map();
    for (const { player, controller, objectUrl } of old.values()) {
      controller?.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      player.pause();
      player.removeAttribute('src');
      player.load();
    }
    $('emotion-players').replaceChildren();
    lastTrack = null;
  }
  async function bufferTrack(row, url, wav, live) {
    row.controller?.abort();
    const controller = new AbortController();
    row.controller = controller;
    row.wav = wav;
    row.loading = true;
    row.failed = false;
    row.retry.hidden = true;
    const timer = setTimeout(() => controller.abort(), 30000);
    const src = new URL(url);
    if (wav) src.searchParams.set('format', 'wav');
    try {
      const response = await fetch(src, {
        credentials: 'same-origin',
        signal: controller.signal,
        cache: 'no-store',
      });
      if (!response.ok) throw new Error('无法加载音频');
      const blob = await response.blob();
      if (!live() || row.controller !== controller) return;
      if (!blob.size) throw new Error('空音频');
      if (row.objectUrl) URL.revokeObjectURL(row.objectUrl);
      row.objectUrl = URL.createObjectURL(blob);
      row.player.src = row.objectUrl;
      row.player.load();
      if (row.playWhenReady) {
        row.playWhenReady = false;
        row.player.play().catch(() => {
          if (live()) notice('音频已就绪，请点击播放器播放。');
        });
      }
    } catch (error) {
      if (!live() || row.controller !== controller) return;
      row.failed = true;
      row.retry.hidden = false;
      row.playWhenReady = false;
    } finally {
      clearTimeout(timer);
      if (live() && row.controller === controller) {
        row.loading = false;
        updateTrackStatus(row);
      }
    }
  }
  function updateTrackStatus(row) {
    const text = row.failed
      ? '加载失败'
      : row.loading
        ? '正在缓冲…'
        : heard(row.key)
          ? '已完整听过'
          : '可播放';
    if (row.status.textContent !== text) row.status.textContent = text;
  }
  function mount() {
    clearTracks();
    const item = state.item,
      comparison = part() === 1;
    currentDescription = 0;
    delete $('emotion-rating-list').dataset.item;
    const ordinal = item.ordinal,
      lang = { zh: '中文', en: '英文' }[item.emotion.lang] || item.emotion.lang;
    $('emotion-position').textContent = '第 ' + ordinal + ' / ' + state.task.count + ' 题 · ' + lang;
    $('emotion-title').textContent = comparison ? '聆听参考与两个候选' : '聆听语音，判断主要情感';
    if (listener()) $('emotion-title').textContent = comparison ? '试听参考与候选 A、B' : '试听语音';
    const variants = item.audio_variants || [];
    const required = comparison
      ? [
          ['ref', 'final', 'R'],
          ['A', 'A', 'A'],
          ['B', 'B', 'B'],
        ]
      : [['clip', 'final', '空格']];
    for (const [key, variantId, shortcut] of required) {
      const box = el('div', null, 'emotion-track'),
        heading = el('div');
      const label = el('strong', trackNames[key]),
        status = el('small', '待听');
      label.append(' ', el('kbd', shortcut));
      heading.append(label, status);
      const player = el('audio');
      player.controls = true;
      player.preload = 'metadata';
      player.setAttribute('aria-label', trackNames[key]);
      const retry = button(
        '重新加载',
        () => {
          if (live()) bufferTrack(row, row.url, row.wav, live);
        },
        'quiet'
      );
      retry.hidden = true;
      heading.append(retry);
      const row = { player, status, retry, key, failed: false, loading: false };
      tracks.set(key, row);
      box.append(heading, player);
      $('emotion-players').append(box);
      const live = () => state.item === item && tracks.get(key) === row && active();
      player.addEventListener('play', () => {
        if (!live()) return;
        lastTrack = key;
        for (const [other, track] of tracks) if (other !== key) track.player.pause();
        onPlay();
      });
      player.addEventListener('pause', () => {
        if (live()) onPause(isPlaying());
      });
      player.addEventListener('ended', () => {
        if (!live()) return;
        if (!heard(key) && !locked() && hasListenedToTrack(player)) {
          change({ heard: comparison ? { ...state.payload.heard, [key]: true } : true });
        }
        onPause(isPlaying());
      });
      player.addEventListener('error', () => {
        if (!live() || !row.objectUrl || row.loading) return;
        if (!row.wav) {
          bufferTrack(row, row.url, true, live);
          updateTrackStatus(row);
        } else {
          row.failed = true;
          retry.hidden = false;
          updateTrackStatus(row);
        }
      });
      const v = variants.find((v) => v.id === variantId);
      if (v) {
        const url = new URL(v.url, location.origin);
        if (url.origin === location.origin && url.pathname.startsWith('/api/')) {
          row.url = url.href;
          bufferTrack(row, row.url, !player.canPlayType('audio/flac'), live);
        } else row.failed = true;
      } else row.failed = true;
    }
    $('emotion-comparison').hidden = !comparison;
    $('emotion-judgment').hidden = comparison;
    $('emotion-key-help').textContent = comparison
      ? 'R、A、B 播放或暂停对应片段，空格控制最近使用的播放器。1、2、3 选择答案，Enter 或 → 完成并进入下一题，← 返回上一题。'
      : '空格播放或暂停。1–8 选择类别，Q、W、E 选择强度，X 勾选音频问题，Enter 确认。查看描述后，1–5 给当前描述打分，↑ ↓ 切换描述，Enter 或 → 完成，← 返回。备注框内按 Esc 退出输入。';
    $('emotion-finish').hidden = true;
    refresh();
  }
  function radioGroup(id, options, value, disabled, shortcuts, select) {
    const group = $(id);
    if (!group.children.length) {
      for (const [i, [code, text]] of options.entries()) {
        const label = el('label'),
          input = el('input');
        input.type = 'radio';
        input.name = id;
        input.value = code;
        input.addEventListener('change', () => select(code));
        label.append(input, document.createTextNode(text));
        if (shortcuts) label.append(el('kbd', shortcuts[i]));
        group.append(label);
      }
    }
    for (const input of group.querySelectorAll('input')) {
      input.checked = input.value === String(value);
      if (input.disabled !== !!disabled) input.disabled = !!disabled;
    }
  }
  function getDescriptions() {
    return state.item?.emotion?.descs || [];
  }
  function rate(descriptionIndex, score) {
    if (committing || state.busy) return;
    const descriptions = getDescriptions();
    if (!descriptions[descriptionIndex] || locked() || !state.payload.confirmed) return;
    currentDescription = (descriptionIndex + 1) % descriptions.length;
    change({ desc: { ...state.payload.desc, [descriptions[descriptionIndex].id]: score } });
  }
  function markDescription(index) {
    currentDescription = index;
    [...$('emotion-rating-list').children].forEach((box, i) => box.classList.toggle('current', i === index));
  }
  function renderRatings() {
    const list = $('emotion-rating-list');
    const descriptions = getDescriptions();
    if (list.dataset.item !== state.item.id) {
      list.replaceChildren();
      list.dataset.item = state.item.id;
      descriptions.forEach((description, index) => {
        const row = el('div', null, 'emotion-rating'),
          title = '描述 ' + (index + 1);
        const group = el('div', null, 'emotion-choices');
        group.id = 'emotion-score-' + index;
        group.setAttribute('role', 'radiogroup');
        group.setAttribute('aria-label', title);
        row.append(el('b', title), el('p', description.text), group);
        list.append(row);
        row.addEventListener('pointerdown', () => markDescription(index));
        row.addEventListener('focusin', () => markDescription(index));
      });
    }
    descriptions.forEach((description, index) => {
      list.children[index].classList.toggle('current', index === currentDescription);
      radioGroup(
        'emotion-score-' + index,
        [1, 2, 3, 4, 5].map((n) => [n, n]),
        state.payload.desc?.[description.id],
        locked() || committing,
        null,
        (n) => rate(index, n)
      );
    });
  }
  function ready() {
    if (part() === 1) return ['ref', 'A', 'B'].every(heard) && !!state.payload.choice;
    return (
      state.payload.confirmed &&
      getDescriptions().length === 4 &&
      getDescriptions().every((d) => Number.isInteger(state.payload.desc?.[d.id]))
    );
  }
  function refresh() {
    if (!active() || !state.item) return;
    if (listener()) {
      const position = state.item.ordinal;
      $('listen-previous').disabled = position <= 1;
      $('listen-next').disabled = position >= state.task.count;
      return;
    }
    const p = state.payload,
      comparison = part() === 1,
      frozen = locked() || committing;
    const missingTracks = [];
    for (const [key, row] of tracks) {
      updateTrackStatus(row);
      if (!heard(key)) missingTracks.push(trackNames[key]);
    }
    $('emotion-audio-hint').textContent = missingTracks.length
      ? '请从头到尾听完' + missingTracks.join('、') + '。可以反复播放。'
      : '已完整听过本题音频，可以重听。';
    let hint = '';
    if (comparison) {
      radioGroup(
        'emotion-choice',
        choices,
        p.choice,
        frozen || !!missingTracks.length,
        ['1', '2', '3'],
        (choice) => change({ choice })
      );
      if (!p.choice)
        hint = missingTracks.length
          ? '听完三段音频后即可选择。'
          : '请选择更接近参考的候选，或选择「难以区分」。';
    } else {
      const disableJudgment = frozen || !p.heard || p.confirmed;
      radioGroup(
        'emotion-category',
        categories,
        p.category,
        disableJudgment,
        ['1', '2', '3', '4', '5', '6', '7', '8'],
        (category) => change({ category })
      );
      radioGroup(
        'emotion-intensity',
        intensities,
        p.intensity,
        disableJudgment,
        ['Q', 'W', 'E'],
        (intensity) => change({ intensity })
      );
      $('emotion-issue').checked = !!p.issue;
      $('emotion-issue').disabled = disableJudgment;
      $('emotion-confirm-row').hidden = !!p.confirmed;
      $('emotion-confirm').disabled = frozen || !p.heard || !p.category || !p.intensity;
      $('emotion-lock-note').textContent =
        p.confirmed && !state.item.review?.payload?.confirmed
          ? '初判等待服务器确认，收到确认后显示四条描述。'
          : p.confirmed
            ? '类别、强度和音频问题已确认并锁定。需要更正时请写在备注里。'
            : '确认后将锁定以上判定，同时显示四条待评描述。';
      $('emotion-descriptions').hidden = !p.confirmed || getDescriptions().length === 0;
      if (!$('emotion-descriptions').hidden) {
        renderRatings();
        if ($('emotion-comment').value !== (p.comment || '')) $('emotion-comment').value = p.comment || '';
        $('emotion-comment').disabled = frozen;
      }
      if (!p.heard) hint = '完整听一遍后即可判断。';
      else if (!p.confirmed) hint = '请选择类别、强度，然后确认以查看描述。';
      else if (!getDescriptions().length) hint = '正在同步初判，四条描述会在确认后显示。';
      else if (!ready()) hint = '请给四条描述分别打 1–5 分。';
    }
    if (locked())
      hint =
        part() === 1 && state.task.part1_locked
          ? '已进入第二部分，本部分答卷已锁定，可回看和导出。'
          : '当前任务为只读。';
    $('emotion-needs').textContent = hint;
    $('emotion-needs').hidden = !hint;
    $('emotion-next').disabled = frozen || !ready();
    $('emotion-save').disabled = frozen;
    $('emotion-previous').disabled = committing || (state.items[0]?.id === state.item.id && state.page === 1);
  }
  async function confirmJudgment() {
    if (state.busy || committing || $('emotion-confirm').disabled) return;
    if (state.conflict) {
      await flushSave();
      return;
    }
    change({ confirmed: true });
    committing = true;
    state.busy = true;
    refresh();
    try {
      if (!(await flushSave())) return;
      await reloadDescriptions();
    } catch (error) {
      fail(error);
    } finally {
      committing = false;
      state.busy = false;
      refresh();
    }
  }
  async function reloadDescriptions() {
    if (
      !active() ||
      !state.item ||
      part() !== 2 ||
      !state.item.review?.payload?.confirmed ||
      getDescriptions().length
    )
      return;
    const item = state.item,
      data = await api(
        '/api/tasks/' + encodeURIComponent(state.task.id) + '/items/' + encodeURIComponent(item.id)
      );
    if (state.item === item) {
      item.emotion = data.emotion;
      refresh();
    }
  }
  async function finishAndAdvance() {
    if (state.busy || committing || !ready() || locked()) return;
    state.busy = true;
    committing = true;
    refresh();
    pause();
    try {
      if (!(await flushSave(true))) return;
      if (state.task.reviewed >= state.task.count) {
        const box = $('emotion-finish');
        box.hidden = false;
        if (state.session.role === 'developer') {
          box.textContent =
            part() === 1 ? '第一部分已全部完成，比较题答案已保存。' : '第二部分已全部完成，评分已保存。';
        } else {
          box.textContent =
            part() === 1
              ? '第一部分已全部完成。进入第二部分时，比较题答案将锁定。'
              : '两部分听审已完成，结果已保存到工作台。';
          if (part() === 1)
            box.append(
              button(
                '前往第二部分',
                () => transition(() => openTask('emotion-listening-rating-202611')),
                'primary'
              )
            );
        }
        box.scrollIntoView({ block: 'nearest' });
      } else if (state.items.at(-1)?.id === state.item.id && state.page * state.limit >= state.total) {
        await resume();
      } else await move(1);
    } catch (error) {
      fail(error);
    } finally {
      state.busy = false;
      committing = false;
      refresh();
    }
  }
  function toggle(key) {
    const row = tracks.get(key);
    if (!row) return;
    const player = row.player;
    if (row.loading) {
      for (const track of tracks.values()) if (row !== track) track.playWhenReady = false;
      row.playWhenReady = !row.playWhenReady;
      return;
    }
    if (row.failed) {
      row.retry.click();
      return;
    }
    if (player.paused) player.play().catch(() => notice('音频播放未成功，请点击播放器重试。', 'warning'));
    else player.pause();
  }
  function keydown(e) {
    if (!active() || !state.item || state.busy || e.altKey || e.ctrlKey || e.metaKey || e.isComposing) return;
    if (e.target.closest('textarea,input[type=text],input[type=search],select')) {
      if (e.key === 'Escape') e.target.blur();
      return;
    }
    if (
      !e.target.closest('#emotion-form') &&
      (e.target.closest('button,input,a,summary') || (e.key === 'Enter' && e.target.tagName !== 'BODY'))
    )
      return;
    if (
      e.key === 'Enter' &&
      e.target.closest('summary,#emotion-previous,#emotion-save,#emotion-my-export,#emotion-finish')
    )
      return;
    if (listener()) {
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        $(e.key === 'ArrowRight' ? 'listen-next' : 'listen-previous').click();
        e.preventDefault();
      }
      return;
    }
    const n = /^[1-8]$/.test(e.key) ? Number(e.key) : 0,
      compare = part() === 1;
    let handled = true;
    const pick = (id, index) => $(id).querySelectorAll('input')[index]?.click();
    const hot = e.key.toUpperCase();
    if (compare && ['R', 'A', 'B'].includes(hot)) {
      if (!e.repeat) toggle(hot === 'R' ? 'ref' : hot);
    } else if (e.code === 'Space') {
      if (!e.repeat) toggle(lastTrack || (compare ? 'ref' : 'clip'));
    } else if (compare && n >= 1 && n <= 3) pick('emotion-choice', n - 1);
    else if (!compare && !state.payload.confirmed && n) pick('emotion-category', n - 1);
    else if (!compare && !state.payload.confirmed && ['Q', 'W', 'E'].includes(hot))
      pick('emotion-intensity', ['Q', 'W', 'E'].indexOf(hot));
    else if (!compare && !state.payload.confirmed && hot === 'X') $('emotion-issue').click();
    else if (!compare && state.payload.confirmed && n && n <= 5) rate(currentDescription, n);
    else if (
      !compare &&
      state.payload.confirmed &&
      ['ArrowUp', 'ArrowDown'].includes(e.key) &&
      getDescriptions().length
    ) {
      const length = getDescriptions().length;
      markDescription((currentDescription + (e.key === 'ArrowUp' ? length - 1 : 1)) % length);
    } else if (e.key === 'Enter' || e.key === 'ArrowRight') {
      if (!e.repeat)
        (!compare && !state.payload.confirmed && e.key === 'Enter'
          ? $('emotion-confirm')
          : $('emotion-next')
        ).click();
    } else if (e.key === 'ArrowLeft') $('emotion-previous').click();
    else handled = false;
    if (handled) e.preventDefault();
  }
  async function exportOwn() {
    if (!active()) return;
    try {
      if (!(await flushSave())) return;
      const id = state.task.id,
        data = await api('/api/tasks/' + encodeURIComponent(id) + '/my-export');
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      );
      const link = el('a');
      link.href = url;
      link.download = id + '-my-results.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      fail(error);
    }
  }
  $('emotion-issue').addEventListener('change', (e) => change({ issue: e.target.checked }));
  $('emotion-comment').addEventListener('input', (e) => change({ comment: e.target.value }));
  $('emotion-confirm').addEventListener('click', () => confirmJudgment().catch(fail));
  $('emotion-next').addEventListener('click', finishAndAdvance);
  $('listen-previous').addEventListener('click', () => transition(() => move(-1)));
  $('listen-next').addEventListener('click', () => transition(() => move(1)));
  $('emotion-previous').addEventListener('click', () => transition(() => move(-1)));
  $('emotion-save').addEventListener('click', async () => {
    try {
      if (await flushSave()) await reloadDescriptions();
    } catch (error) {
      fail(error);
    }
  });
  $('emotion-my-export').addEventListener('click', exportOwn);
  return {
    active,
    part,
    locked,
    pause,
    isPlaying,
    clearTracks,
    mount,
    refresh,
    emptyPayload,
    keydown,
    reloadDescriptions,
    exportOwn,
  };
};
