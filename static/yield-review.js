'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const label = { tianjin: '天津话', shanghai: '上海话', chuanyu: '川渝方言' };
  const stageName = { segmentation: '未成片', quality: '音质', candidate: '方言' };
  const reasonName = {
    outside_vad: 'VAD 未检出语音',
    vad_speech_in_overlap: 'VAD 判为语音且多人重叠',
    vad_without_speaker_turn: 'VAD 判为语音但没有说话人归属',
    vad_single_short_context: '可用的单说话人上下文不足 5 秒',
    speaker_context_below_minimum: '可用的单说话人上下文不足 5 秒',
    low_dnsmos_ovrl: '综合音质低于 3',
    low_dnsmos_sig: '语音质量低于 3',
    low_dnsmos_bak: '背景质量低于 3',
    dialect_both_negative: '两种天津话模型均低于 0.5',
    regional_label_rule_negative: '未满足该地的自然标签规则',
  };
  const modelName = {
    D: 'HuBERT',
    E: 'TeleSpeech',
    firered_lid: 'FireRed LID',
    dolphin_cn_small: 'Dolphin CN-small',
    dolphin_base: 'Dolphin 多语 base',
  };
  const api = '/api/yield-review';
  const state = {
    session: null,
    data: null,
    reviews: {},
    reg: 'tianjin',
    tab: 'metrics',
    sample: null,
    unit: 'h',
    dirty: false,
    saving: false,
  };
  const el = (tag, text, cls) => {
    const d = document.createElement(tag);
    if (text != null) d.textContent = text;
    if (cls) d.className = cls;
    return d;
  };
  const fmt = (n) =>
    Number(n).toLocaleString('zh-CN', { maximumFractionDigits: 2, minimumFractionDigits: 2 });
  function msg(s) {
    $('message').textContent = s || '';
  }
  async function request(url, opts = {}) {
    const h = {
      'Content-Type': 'application/json',
      ...(opts.method && opts.method !== 'GET' && url !== '/api/login'
        ? { 'X-Workbench-Session': state.session?.client_session_token || '' }
        : {}),
    };
    const res = await fetch(url, { credentials: 'same-origin', cache: 'no-store', ...opts, headers: h });
    const val = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(val.message || '服务暂时无法响应（' + res.status + '）');
      err.status = res.status;
      err.code = val.error;
      throw err;
    }
    return val;
  }
  function discard() {
    if (state.saving) return false;
    if (!state.dirty) return true;
    if (!confirm('当前样本的复核意见尚未保存。离开并放弃这次编辑？')) return false;
    state.dirty = false;
    return true;
  }
  function parseLocation() {
    const q = new URLSearchParams(location.hash.slice(1));
    state.reg = Object.hasOwn(label, q.get('region')) ? q.get('region') : 'tianjin';
    state.tab = ['metrics', 'listening', 'waves'].includes(q.get('view')) ? q.get('view') : 'metrics';
    const s = q.get('sample');
    state.sample = state.data.samples.some((x) => x.region === state.reg && x.id === s) ? s : null;
  }
  function remember() {
    const q = new URLSearchParams({ region: state.reg, view: state.tab });
    if (state.tab === 'listening' && state.sample) q.set('sample', state.sample);
    history.replaceState(null, '', '#' + q.toString());
  }
  function regions() {
    const home = $('overview');
    home.replaceChildren();
    Object.keys(label).forEach((r) => {
      const stages = state.data.regions[r].stages,
        rate = stages.published.seconds / stages.raw.seconds;
      const b = el('button');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(r === state.reg));
      b.append(
        el('b', label[r]),
        el('strong', (rate * 100).toFixed(2) + '%'),
        el('span', fmt(stages.published.hours) + ' / ' + fmt(stages.raw.hours) + ' h', 'data-line')
      );
      b.addEventListener('click', () => {
        if (r === state.reg || !discard()) return;
        state.reg = r;
        state.sample = null;
        previousFilter = 'all';
        $('sampleFilter').value = 'all';
        $('waveFilter').value = '';
        render();
      });
      home.append(b);
    });
  }
  function halt() {
    document.querySelectorAll('audio').forEach((a) => a.pause());
  }
  function render() {
    halt();
    regions();
    document
      .querySelectorAll('[data-tab]')
      .forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === state.tab)));
    ['metrics', 'listening', 'waves'].forEach((t) => ($(t).hidden = t !== state.tab));
    if (state.tab === 'metrics') {
      const target = $('metricsBody'),
        r = state.data.regions[state.reg];
      window.YieldMetrics.metrics(target, state.data, state.reg, state.unit);
      const losses = r.exclusive_loss,
        short = r.upstream.exclusive_uncut.vad_single_short_context;
      const largest = [
        ['未成片', losses.unsliced],
        ['音质门', losses.quality],
        ['方言门', losses.dialect],
      ].sort((a, b) => b[1].seconds - a[1].seconds)[0];
      const takeaway = el(
        'p',
        '时长减少最多的环节是' +
          largest[0] +
          '（' +
          fmt(largest[1].seconds / 3600) +
          ' 小时）。已检出语音但同一说话人可用上下文短于 5 秒，合计 ' +
          fmt(short.hours) +
          ' 小时，占未成片时长的 ' +
          (short.fraction_of_uncut * 100).toFixed(1) +
          '%。',
        'note'
      );
      target.prepend(takeaway);
      for (const sect of target.querySelectorAll('section')) {
        const title = sect.querySelector('h2,h3')?.textContent || '';
        const stage = title.includes('未成片')
          ? 'segmentation'
          : title.includes('DNSMOS')
            ? 'quality'
            : title.includes('判别路径')
              ? 'candidate'
              : null;
        if (!stage) continue;
        const b = el('button', '试听本地区的' + stageName[stage] + '落选样本');
        b.type = 'button';
        b.addEventListener('click', () => {
          state.tab = 'listening';
          state.sample = null;
          previousFilter = stage;
          $('sampleFilter').value = stage;
          render();
          $('listenTitle').scrollIntoView({ block: 'start' });
        });
        sect.append(b);
      }
      const trace = detail('统计范围、技术失败与数据核验');
      trace.className = 'metric-section';
      trace.append(
        el(
          'p',
          '每个地区仅汇总本页快照已发布的波次。计算错误、待卡、重试不计为质量或方言退选。天津第 43 波及上海第 27 波的成功批次提供试听材料。川渝第 8 波包含一次解码修复，正式发布后才并入汇总。'
        )
      );
      trace.append(
        el(
          'p',
          '统计中的方言命中描述机器候选，例子按环节和分数挑选。它们可核对拒收依据，估计整体误拒率需要另做随机抽样。'
        ),
        el('p', '本地区发布目录指纹 ' + state.data.snapshot.catalogs[state.reg])
      );
      const raw = el('a', '下载完整统计与样本清单（JSON）');
      raw.href = api + '/data';
      raw.download = '三地生产复核快照.json';
      trace.append(raw);
      target.append(trace);
    }
    if (state.tab === 'waves') {
      $('wavesTitle').textContent = label[state.reg] + '逐波明细';
      window.YieldMetrics.waves($('waveTable'), state.data, state.reg, $('waveFilter').value);
    }
    if (state.tab === 'listening') listen();
    remember();
  }
  function player(file, caption) {
    const f = el('figure'),
      a = el('audio');
    a.preload = 'none';
    a.controls = true;
    a.src = api + '/audio/' + encodeURIComponent(file);
    a.addEventListener('play', () =>
      document.querySelectorAll('audio').forEach((other) => {
        if (other !== a) other.pause();
      })
    );
    f.append(el('figcaption', caption), a);
    return f;
  }
  function detail(title) {
    const d = el('details');
    d.append(el('summary', title));
    return d;
  }
  function listen() {
    const all = state.data.samples.filter((x) => x.region === state.reg),
      items = all.filter((x) => $('sampleFilter').value === 'all' || x.stage === $('sampleFilter').value);
    const selected = items.find((x) => x.id === state.sample) || items[0];
    state.sample = selected?.id || null;
    $('listenTitle').textContent = label[state.reg] + '落选试听';
    $('reviewProgress').textContent =
      '已留存复核 ' +
      all.filter((x) => state.reviews[x.id] && (state.reviews[x.id].decision || state.reviews[x.id].note))
        .length +
      ' / ' +
      all.length +
      ' 条';
    const list = $('sampleList');
    list.replaceChildren();
    items.forEach((x) => {
      const done = state.reviews[x.id];
      const b = el(
        'button',
        x.id.slice(-2) + '　' + (done && (done.decision || done.note) ? '已复核' : '待复核')
      );
      b.type = 'button';
      b.setAttribute('aria-current', String(x.id === state.sample));
      b.addEventListener('click', () => {
        if (x.id === state.sample || !discard()) return;
        state.sample = x.id;
        render();
      });
      list.append(b);
    });
    const panel = $('samplePanel');
    panel.replaceChildren();
    if (!selected) {
      panel.append(el('p', '该筛选条件下没有样本。'));
      return;
    }
    const x = selected,
      review = state.reviews[x.id] || { decision: '', note: '', revision: 0 };
    panel.append(
      el('h3', label[state.reg] + ' · 样本 ' + x.id.slice(-2)),
      el('p', (x.end - x.start).toFixed(2) + ' 秒', 'caption'),
      player(x.audition || x.raw, x.audition ? '模型使用的声音' : '采集原音')
    );
    if (x.audition) {
      const raw = detail('试听同一时段的采集原音');
      raw.append(player(x.raw, '未经流程处理的对照'));
      panel.append(raw);
    }
    const d = detail('展开拒收环节、模型分数与来源');
    d.className = 'evidence';
    d.append(el('p', x.label + '。' + x.reasons.map((k) => reasonName[k] || k).join('、') + '。', 'note'));
    if (Object.keys(x.mos).length)
      d.append(
        el(
          'p',
          'DNSMOS　SIG ' +
            x.mos.sig.toFixed(4) +
            '　BAK ' +
            x.mos.bak.toFixed(4) +
            '　OVRL ' +
            x.mos.ovrl.toFixed(4) +
            '。三项均须达到 3.0。'
        )
      );
    if (x.stage === 'quality') d.append(el('p', '流程在音质门停止，该片段没有方言预测。'));
    if (x.stage === 'segmentation')
      d.append(el('p', '该区间与同一来源的全部已切片区间重叠 0 帧。未进入 DNSMOS 或方言模型。'));
    for (const [k, v] of Object.entries(x.models)) {
      const desc =
        v.p_tianjin != null
          ? '天津话分数 ' + v.p_tianjin.toPrecision(4)
          : (v.raw_label || '跳过本模型') +
            (typeof v.confidence === 'number' ? '，置信分 ' + v.confidence.toFixed(4) : '');
      d.append(el('p', (modelName[k] || k) + '　' + desc));
    }
    const source = el('p');
    source.append(
      el('b', x.title),
      el('br'),
      el(
        'span',
        '原音 ' + x.start.toFixed(3) + '–' + x.end.toFixed(3) + ' 秒 · 波次 ' + x.wave + ' · 批次 ' + x.batch
      ),
      el('br'),
      el('code', x.source_id)
    );
    d.append(source);
    if (x.source_url && /^https?:\/\//.test(x.source_url)) {
      const a = el('a', '查看采集来源');
      a.href = x.source_url;
      a.target = '_blank';
      a.rel = 'noreferrer';
      d.append(a);
    }
    const tech = detail('时间轴与文件校验');
    tech.append(
      el('p', '原始路径 ' + x.source_path),
      el('p', '原文件 SHA-256 ' + x.source_sha256),
      el('p', '推理记录 ' + x.evidence)
    );
    if (x.audio) tech.append(el('p', '模型输入 PCM SHA-256 ' + x.audio.pcm_sha256));
    if (x.measurements) {
      const pre = el('pre', JSON.stringify(x.measurements, null, 2));
      pre.style.whiteSpace = 'pre-wrap';
      tech.append(pre);
    }
    d.append(tech);
    panel.append(d);
    const form = el('form');
    form.className = 'review-form';
    const l1 = el('label', '本次退选是否合理'),
      select = el('select');
    select.id = 'decision';
    for (const [v, t] of [
      ['', '选择判断'],
      ['agree', '同意退选'],
      ['disagree', '建议保留或重新处理'],
      ['unsure', '不确定'],
    ]) {
      const o = el('option', t);
      o.value = v;
      select.append(o);
    }
    select.value = review.decision;
    l1.append(select);
    const l2 = el('label', '复核意见'),
      note = el('textarea');
    note.id = 'reviewNote';
    note.rows = 3;
    note.maxLength = 2000;
    note.placeholder = '例如：原音中有完整发言，切片边界是否过严？';
    note.value = review.note;
    l2.append(note);
    const save = el('button', '保存复核'),
      status = el('span', review.revision ? '已保存 · 第 ' + review.revision + ' 版' : '', 'save-state');
    status.setAttribute('aria-live', 'polite');
    save.type = 'submit';
    form.append(l1, l2, save, status);
    panel.append(form);
    form.addEventListener('input', () => {
      state.dirty = true;
      status.textContent = '有未保存的修改';
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (state.saving) return;
      state.saving = true;
      save.disabled = true;
      select.disabled = true;
      note.disabled = true;
      try {
        const r = await request(api + '/reviews', {
          method: 'PUT',
          body: JSON.stringify({
            sample_id: x.id,
            base_revision: review.revision,
            decision: select.value,
            note: note.value,
          }),
        });
        state.reviews[x.id] = r;
        state.dirty = false;
        review.revision = r.revision;
        status.textContent = '已保存 · 第 ' + r.revision + ' 版';
        $('reviewProgress').textContent =
          '已留存复核 ' +
          all.filter((v) => state.reviews[v.id] && (state.reviews[v.id].decision || state.reviews[v.id].note))
            .length +
          ' / ' +
          all.length +
          ' 条';
        const current = list.querySelector('[aria-current=true]');
        if (current)
          current.textContent = x.id.slice(-2) + '　' + (r.note || r.decision ? '已复核' : '待复核');
      } catch (err) {
        status.textContent =
          err.status === 409
            ? '其他页面已更新复核或登录身份。请复制本页意见，刷新后核对再保存。'
            : err.message;
      } finally {
        save.disabled = false;
        note.disabled = false;
        select.disabled = false;
        state.saving = false;
      }
    });
  }
  async function enter(s) {
    if (!s.authenticated || s.role !== 'developer') {
      if (s.authenticated) msg('当前身份没有开发者权限。可以在此使用开发者访问码登录。');
      return;
    }
    const [data, reviews] = await Promise.all([request(api + '/data'), request(api + '/reviews')]);
    state.session = s;
    state.data = data;
    state.reviews = reviews.reviews || {};
    parseLocation();
    $('account').textContent = s.reviewer + ' · 开发者';
    $('period').textContent =
      '统计快照 ' +
      data.snapshot.timestamp.slice(0, 16).replace('T', ' ') +
      '（北京时间） · ' +
      data.snapshot.total_waves +
      ' 个已发布波次 · ' +
      data.snapshot.recordings.toLocaleString('zh-CN') +
      ' 个原料窗口';
    $('signin').hidden = true;
    $('content').hidden = false;
    msg('');
    render();
  }
  $('login').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.currentTarget,
      b = f.querySelector('button');
    b.disabled = true;
    try {
      const sess = await request('/api/login', {
        method: 'POST',
        body: JSON.stringify({ reviewer: f.reviewer.value.trim(), passcode: f.passcode.value }),
      });
      f.passcode.value = '';
      await enter(sess);
    } catch (err) {
      msg(err.message);
    } finally {
      b.disabled = false;
    }
  });
  document.querySelectorAll('[data-tab]').forEach((b) =>
    b.addEventListener('click', () => {
      if (b.dataset.tab === state.tab || !discard()) return;
      state.tab = b.dataset.tab;
      render();
    })
  );
  let previousFilter = 'all';
  $('sampleFilter').addEventListener('change', () => {
    if (!discard()) {
      $('sampleFilter').value = previousFilter;
      return;
    }
    previousFilter = $('sampleFilter').value;
    render();
  });
  $('unit').addEventListener('change', () => {
    state.unit = $('unit').value;
    render();
  });
  $('waveFilter').addEventListener('input', () =>
    window.YieldMetrics.waves($('waveTable'), state.data, state.reg, $('waveFilter').value)
  );
  window.addEventListener('beforeunload', (e) => {
    if (state.dirty) {
      e.preventDefault();
      e.returnValue = '';
    }
  });
  request('/api/session')
    .then(enter)
    .catch((e) => msg(e.message));
})();
