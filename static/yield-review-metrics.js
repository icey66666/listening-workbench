(() => {
  'use strict';

  const names = { tianjin: '天津话', shanghai: '上海话', chuanyu: '川渝方言' };
  const emptyCell = '—';
  const zero = { count: 0, seconds: 0 };
  const numberFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
  const percentFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 2 });
  const stages = [
    ['raw', '冻结原料', null],
    ['segments', '切出片段', 'unsliced'],
    ['quality_pass', '通过 DNSMOS', 'quality'],
    ['dialect_pass', '通过方言门', 'dialect'],
    ['wave_candidates', '波内去重后', 'within_wave_dedup'],
    ['published', '正式发布', 'between_wave_dedup'],
  ];
  const upstreamReasons = [
    ['no_speech_events_before_vad', '前置事件识别未检出语音'],
    ['no_speaker_turns_before_vad', '未检出说话人，提前结束'],
    ['outside_vad', 'VAD 未检出语音'],
    ['vad_speech_in_overlap', 'VAD 有语音，多人重叠'],
    ['vad_single_short_context', '单个说话人上下文不足 5 秒'],
    ['vad_no_feasible_partition', '有说话人，但无法按长度规则切分'],
    ['vad_without_speaker_turn', 'VAD 有语音，无说话人归属'],
  ];
  const qualityFlags = [
    ['low_dnsmos_sig', 'SIG · 语音信号'],
    ['low_dnsmos_bak', 'BAK · 背景噪声'],
    ['low_dnsmos_ovrl', 'OVRL · 总体听感'],
  ];

  function element(name, text, className) {
    const node = document.createElement(name);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function section(parent, title, note) {
    const node = element('section', null, 'metric-section');
    node.append(element('h3', title));
    if (note) node.append(element('p', note, 'caption'));
    parent.append(node);
    return node;
  }
  function detail(parent, title) {
    const d = element('details');
    d.append(element('summary', title));
    parent.append(d);
    return d;
  }
  function table(parent, headers, rows) {
    const wrap = element('div', null, 'tablewrap');
    const t = element('table'),
      head = t.createTHead().insertRow(),
      body = t.createTBody();
    for (const h of headers) {
      const th = element('th', h);
      th.scope = 'col';
      head.append(th);
    }
    for (const cells of rows) {
      const row = body.insertRow();
      for (const [i, v] of cells.entries()) {
        const c = element(i === 0 ? 'th' : 'td');
        if (i === 0) c.scope = 'row';
        c.append(v ?? emptyCell);
        row.append(c);
      }
    }
    wrap.append(t);
    parent.append(wrap);
  }
  function count(x) {
    return Number.isFinite(x) ? numberFormat.format(x) : emptyCell;
  }
  function time(s, unit) {
    if (!Number.isFinite(s)) return emptyCell;
    const v = Math.max(0, s) / (unit === 's' ? 1 : 3600);
    return v > 1e-9 && v < 0.0005 ? '<0.001' : numberFormat.format(v);
  }
  function pct(n, d) {
    return Number.isFinite(n) && d > 0 ? percentFormat.format(Math.max(n, 0) / d) : emptyCell;
  }
  function unitTitle(unit) {
    return unit === 's' ? '秒' : '小时';
  }
  function bar(n, d) {
    const box = element('div'),
      track = element('div', null, 'bar-value'),
      fill = element('span');
    fill.style.width = Math.min(100, Math.max(0, d > 0 ? (n / d) * 100 : 0)) + '%';
    track.setAttribute('aria-hidden', 'true');
    track.append(fill);
    box.append(pct(n, d), track);
    return box;
  }
  function difference(a, b) {
    return { count: a.count - b.count, seconds: Math.max(0, a.seconds - b.seconds) };
  }
  function observations(parent, label, records, base, unit, labels, noun = '片段') {
    table(
      parent,
      ['观察项', noun + '数', '时长（' + unitTitle(unit) + '）', label + '条数占比', label + '时长占比'],
      labels.map(([key, name]) => {
        const v = records[key] || zero;
        return [
          name,
          count(v.count),
          time(v.seconds, unit),
          pct(v.count, base.count),
          pct(v.seconds, base.seconds),
        ];
      })
    );
  }
  function cascade(parent, values, losses, unit) {
    const ut = unitTitle(unit);
    table(
      parent,
      [
        '环节',
        '保留数量',
        '保留' + ut,
        '本级减少条数',
        '本级减少' + ut,
        '本级条数通过率',
        '本级时长通过率',
        '本级减少 / 原料时长',
      ],
      stages.map(([key, title, loss], index) => {
        const v = values[key],
          before = index ? values[stages[index - 1][0]] : null;
        const drop = losses[loss];
        return [
          title,
          count(v.count),
          time(v.seconds, unit),
          count(drop?.count),
          time(drop?.seconds, unit),
          index > 1 ? pct(v.count, before.count) : emptyCell,
          before ? pct(v.seconds, before.seconds) : emptyCell,
          drop ? pct(drop.seconds, values.raw.seconds) : emptyCell,
        ];
      })
    );
  }
  function uncut(parent, rec, rawSeconds, unit) {
    const rows = upstreamReasons.slice();
    for (const [k, name] of [
      ['missing_vad_observation', '缺少 VAD 记录'],
      ['vad_other_recorded_residual', '其他已记录残余'],
      ['vad_other_unassigned', '其他未归属时间'],
    ]) {
      if (rec.exclusive_uncut[k]?.hours) rows.push([k, name]);
    }
    const unsliced = rec.uncut_hours * 3600;
    table(
      parent,
      ['未成片原因', '时长（' + unitTitle(unit) + '）', '占未成片时长', '占原料时长'],
      rows.map(([key, title]) => {
        const n = (rec.exclusive_uncut[key]?.hours || 0) * 3600;
        return [title, time(n, unit), bar(n, unsliced), pct(n, rawSeconds)];
      })
    );
  }
  function labelDetails(parent, caption, values, population, unit) {
    if (!values) return;
    const labels = Object.entries(values)
      .sort((a, b) => b[1].count - a[1].count)
      .map(([s]) => [s, s]);
    observations(detail(parent, caption), '已运行', values, population, unit, labels);
  }
  function routes(parent, reg, g, base, unit) {
    if (reg === 'tianjin') {
      parent.append(
        element(
          'p',
          'D 使用 Chinese HuBERT，E 使用 TeleSpeech。两套四分类器均完成推理后，任一模型的天津概率达到 0.5 即入选。四种组合互斥，分母为通过音质门的片段。'
        )
      );
      observations(parent, '入门', g.tianjin_votes, base, unit, [
        ['D_and_E', 'D 与 E 都判天津'],
        ['D_only', '仅 D 判天津'],
        ['E_only', '仅 E 判天津'],
        ['neither', '两者均未判天津'],
      ]);
      labelDetails(parent, '查看 FireRed LID 的辅助语言标签', g.tianjin_lid, base, unit);
    } else if (reg === 'shanghai') {
      parent.append(
        element(
          'p',
          'FireRed LID 判为吴语后运行 Dolphin CN-small。若未输出上海话，再运行多语 Dolphin base。两套 Dolphin 均按自然输出 zh-SHANGHAI 判定。'
        )
      );
      observations(parent, '入门', g.shanghai_route, base, unit, [
        ['non_wu', 'FireRed 非吴语，退出'],
        ['cn_small_hit', 'CN-small 命中上海话'],
        ['base_rescue', '多语 base 补回上海话'],
        ['wu_neither', 'FireRed 为吴语，两次复判均未命中'],
      ]);
      labelDetails(parent, '查看 FireRed LID 的全部自然标签', g.firered_labels, base, unit);
      labelDetails(
        parent,
        '查看 CN-small 在吴语候选上的自然标签',
        g.shanghai_cn_small_labels,
        g.shanghai_cn_small_status.ok || zero,
        unit
      );
      labelDetails(
        parent,
        '查看多语 base 在补判片段上的自然标签',
        g.shanghai_base_labels,
        g.shanghai_base_status.ok || zero,
        unit
      );
    } else {
      parent.append(
        element(
          'p',
          '来源清单限定川渝汉地方言范围。FireRed LID 自然输出 zh xinan 时接收片段；具体地方口音仍需试听确认。'
        )
      );
      observations(parent, '入门', g.chuanyu_fire, base, unit, [
        ['positive', 'FireRed 输出 zh xinan'],
        ['negative', 'FireRed 输出其他标签'],
      ]);
      labelDetails(parent, '查看 FireRed LID 的全部自然标签', g.firered_labels, base, unit);
    }
  }
  function appendCoverage(root, v, g, unit) {
    const raw = v.coverage,
      input = v.stages.segments,
      gated = v.stages.dialect_pass;
    const p = section(
      root,
      '分离、增强与双 ASR',
      '处理覆盖按运行对象统计。源窗口可产生多个片段，各级覆盖时长可能包含同一段音频。'
    );
    const windows = detail(p, '录音窗口覆盖与按需人声分离');
    observations(
      windows,
      '全部窗口',
      raw,
      raw.processed,
      unit,
      [
        ['normalized', '完成规范化'],
        ['events', '完成语音与音乐事件识别'],
        ['separation', '实际使用人声分离'],
        ['diarization', '完成说话人划分'],
        ['vad', '取得 VAD 结果'],
        ['segmentation', '运行切片'],
      ],
      '窗口'
    );
    if (!g) return;
    if (g.source_separation) {
      observations(
        windows,
        '全部窗口',
        g.source_separation,
        raw.processed,
        unit,
        [
          ['applied', '采用分离音频'],
          ['not_applied', '保留原音'],
          ['not_reached_no_speech_events', '事件识别提前结束，未进入分离'],
        ],
        '窗口'
      );
      windows.append(
        element(
          'p',
          '分离是可选处理路径。采用分离和保留原音的窗口均可进入说话人划分，后续拒收按实际切片与门控结果归因。',
          'caption'
        )
      );
    }
    const e = detail(p, '增强尝试、采用与回退');
    const ef = g.enhancement_fallback || {};
    observations(
      e,
      '全部切片',
      { ...g.enhancement, ...ef, separated: g.separation_segment_evidence?.true },
      input,
      unit,
      [
        ['separated', '源窗口使用了人声分离'],
        ['candidate_audio_generated', '生成增强候选'],
        ['candidate_dnsmos', '增强候选有复评分'],
        ['applied', '最终采用增强音频'],
        ['attempted_reverted_to_input', '尝试增强后最终保留输入'],
        ['fallback_selected', '选用备用增强'],
        ['guard_reverted_to_previous', '备用方案回退到先前选定版本'],
        ['extra_direct_rejections', '增强直接额外拒收'],
      ]
    );
    e.append(
      element('p', '增强与回退行可重合。质量门按最终选定音频评分。源窗口的分离状态由切片继承。', 'caption')
    );
    const asr = element('div');
    p.append(element('h4', '方言门后的转写'), asr);
    const both = g.asr_joint || {},
      q = g.asr_primary || {},
      f = g.asr_verifier || {};
    observations(
      asr,
      '方言通过',
      {
        qwen: q.present_postgate,
        firered: f.present_postgate,
        both: both.both_outputs,
        missing: difference(gated, both.both_outputs || zero),
        rejects: both.extra_asr_rejections,
      },
      gated,
      unit,
      [
        ['qwen', 'Qwen ASR 有输出记录'],
        ['firered', 'FireRed ASR 有输出记录'],
        ['both', '两路均有输出记录'],
        ['missing', '入门后未取得双路输出'],
        ['rejects', 'ASR 额外拒收'],
      ]
    );
    const diag = detail(asr, '查看跳过转写和空文本');
    table(
      diag,
      ['观察项', 'Qwen 条数', 'Qwen ' + unitTitle(unit), 'FireRed 条数', 'FireRed ' + unitTitle(unit)],
      [
        ['skipped_at_quality_gate', '音质门提前退出'],
        ['skipped_at_dialect_gate', '方言门提前退出'],
        ['empty_text', '有输出记录但正文为空'],
      ].map(([key, title]) => [
        title,
        count((q[key] || zero).count),
        time((q[key] || zero).seconds, unit),
        count((f[key] || zero).count),
        time((f[key] || zero).seconds, unit),
      ])
    );
    const diagnostics = g.optional_asr || {};
    if (diagnostics.qwen_original_diagnostic_output) {
      const observed = diagnostics.qwen_original_diagnostic_output;
      diag.append(
        element(
          'p',
          '另有 ' +
            count(observed.count) +
            ' 条、' +
            time(observed.seconds, unit) +
            ' ' +
            unitTitle(unit) +
            ' 留有原始音频的 Qwen 诊断转写，用于增强保护。',
          'caption'
        )
      );
    }
    diag.append(
      element(
        'p',
        '每条切片在同一观察项中最多计一次。提前退出已计入音质门或方言门；有输出记录的片段仍可能包含空正文。',
        'caption'
      )
    );
  }

  function metrics(el, data, region, unit = 'h') {
    const v = data.regions[region];
    el.replaceChildren();
    if (!v) return;
    const s = v.stages,
      g = v.models?.groups,
      up = v.upstream,
      ut = unitTitle(unit);
    const main = section(
      el,
      names[region] + '产出漏斗',
      count(v.waves) +
        ' 个已发布波次，原音 ' +
        time(s.raw.seconds, unit) +
        ' ' +
        ut +
        '，净发布 ' +
        time(s.published.seconds, unit) +
        ' ' +
        ut +
        '。按时长计算，原料产率 ' +
        pct(s.published.seconds, s.raw.seconds) +
        '。'
    );
    if (v.production_limits) {
      const live = v.production_limits;
      main.append(
        element(
          'p',
          '新开生产波次采用最短 ' +
            live.minimum +
            ' 秒、目标 ' +
            live.target +
            ' 秒、最长 ' +
            live.maximum +
            ' 秒，DNSMOS 的 SIG / BAK / OVRL 下限分别为 ' +
            [live.sig, live.bak, live.ovrl].join(' / ') +
            '。下面的表格保留统计快照当时的参数。',
          'note'
        )
      );
    }
    cascade(main, s, v.exclusive_loss, unit);
    main.append(
      element(
        'p',
        '原料计整条来源，后续计切片。切片前损失只计时间。本级通过率以上一级为分母；最右列将每一步的净损失折算为全部冻结原音的比例。',
        'caption'
      )
    );
    const source = section(
      el,
      '原音为何未成片',
      '按 24 kHz 采样点移除已成片区域，再对剩余时间求交。' +
        count(up.recordings) +
        ' 个录音窗口共 ' +
        time(up.uncut_hours * 3600, unit) +
        ' ' +
        ut +
        ' 未成片。'
    );
    uncut(source, up, s.raw.seconds, unit);
    source.append(
      element(
        'p',
        '先列 VAD 运行前停止的窗口，再按 VAD 区间、多人重叠、切分残余、说话人归属分配时间，每个采样点只归一类。VAD 外时长包括模型未检出的语音，具体内容可在落选试听中核对。',
        'caption'
      )
    );
    if (v.short_segment_replay) {
      const y = v.short_segment_replay;
      source.append(
        element(
          'p',
          '将历史快照的 5 秒下限改为 2.5 秒，根据已保存的残余区间，另有 ' +
            count(y.extra_groups) +
            ' 组可独立成片，共 ' +
            time(y.extra_cut_hours * 3600, unit) +
            ' ' +
            ut +
            '，其中 VAD 语音 ' +
            time(y.new_vad_speech_hours * 3600, unit) +
            ' ' +
            ut +
            '。这些是送入音质门的额外时长。',
          'note'
        )
      );
    }
    const quality = section(
      el,
      'DNSMOS 音质拒收',
      '这批已发布历史数据按 SIG、BAK、OVRL 均达到 3.0 入门。同一片段可有多项低分。'
    );
    observations(
      quality,
      '音质拒收',
      v.nonexclusive_loss_flags,
      v.exclusive_loss.quality,
      unit,
      qualityFlags
    );
    quality.append(element('h4', '最低一项分数距门槛有多远'));
    const bins = {};
    for (const [key, value] of Object.entries(v.margin || {}))
      bins[key] = { count: value.clips, seconds: value.hours * 3600 };
    observations(quality, '音质拒收', bins, v.exclusive_loss.quality, unit, [
      ['min_under_2.8', '最低分 < 2.8'],
      ['min_2.8_to_2.95', '2.8 ≤ 最低分 < 2.95'],
      ['min_2.95_to_3', '2.95 ≤ 最低分 < 3.0'],
    ]);
    quality.append(
      element(
        'p',
        '最低分将每条拒收片段唯一分箱，三行可相加。调整音质阈值后的最终产量还取决于方言判定。',
        'caption'
      )
    );
    if (v.dns_threshold_replay) {
      const replay = v.dns_threshold_replay;
      const block = detail(quality, '试算下调 DNSMOS 门槛');
      block.open = true;
      const picker = element('select');
      picker.setAttribute('aria-label', 'DNSMOS 试算方案');
      for (const [value, title] of [
        ['ovrl_only', '只调 OVRL，SIG / BAK 维持 3.0'],
        ['all', '三项同时调整'],
      ]) {
        const option = element('option', title);
        option.value = value;
        picker.append(option);
      }
      const result = element('div');
      function redraw() {
        result.replaceChildren();
        const scenarios = replay.scenarios.filter((item) => item.mode === picker.value);
        table(
          result,
          ['试算门槛', '新增放行条数', '新增进入方言门（' + ut + '）', '预计新增入库（' + ut + '）'],
          scenarios.map((item) => [
            item.threshold.toFixed(2),
            count(item.count),
            time(item.hours * 3600, unit),
            time(item.estimate_hours * 3600, unit),
          ])
        );
      }
      picker.addEventListener('change', redraw);
      block.append(picker, result);
      redraw();
      block.append(
        element(
          'p',
          '新增放行量来自对已评分音频逐条重放。预计入库量参考同一来源、同波或同地区中最低单项落在 3.0 至 3.1 的已处理片段，按时长推算。新切出的 2.5 至 5 秒语音及重跑增强引起的变化另计。',
          'caption'
        )
      );
      if (replay.probe) {
        const probe = replay.probe;
        block.append(
          element(
            'p',
            '另从可逐采样还原模型输入的历史落选片段补跑方言识别，涵盖 ' +
              count(probe.sources) +
              ' 条来源。下表只统计实际补测的未分离、未增强片段。',
            'caption'
          )
        );
        table(
          block,
          ['最低单项分数段', '实测条数', '方言命中条数', '命中时长（秒）'],
          probe.bands.map((a) => [a.label, count(a.n), count(a.hit), time(a.hit_seconds, 's')])
        );
      }
    }
    const model = section(
      el,
      '方言判别路径',
      '入门 ' +
        count(s.quality_pass.count) +
        ' 条；通过 ' +
        count(s.dialect_pass.count) +
        ' 条，占入门时长 ' +
        pct(s.dialect_pass.seconds, s.quality_pass.seconds) +
        '。这些比例描述生产筛选，准确率和召回率需要独立人工真值。'
    );
    if (g) routes(model, region, g, s.quality_pass, unit);
    else model.append(element('p', '本快照暂无逐模型统计。'));
    appendCoverage(el, v, g, unit);
    const dd = section(
      el,
      '波内去重与跨波发布',
      '比较每波的方言入选、去重后候选和正式发布清单。保留同一口径下的时长差与条数差。'
    );
    table(
      dd,
      [
        '去重范围',
        '输入条数',
        '保留条数',
        '净减少条数',
        '净减少' + ut,
        '本级时长通过率',
        '净减少 / 原音时长',
      ],
      [
        ['波内去重', s.dialect_pass, s.wave_candidates, v.exclusive_loss.within_wave_dedup],
        ['跨波去重', s.wave_candidates, s.published, v.exclusive_loss.between_wave_dedup],
      ].map(([title, start, end, loss]) => [
        title,
        count(start.count),
        count(end.count),
        count(loss.count),
        time(loss.seconds, unit),
        pct(end.seconds, start.seconds),
        pct(loss.seconds, s.raw.seconds),
      ])
    );
    if (g?.cross_wave_input_by_mode)
      observations(
        detail(dd, '跨波输入采用的去重策略'),
        '跨波输入',
        g.cross_wave_input_by_mode,
        s.wave_candidates,
        unit,
        [
          ['pcm_exact_v1', '精确 PCM'],
          ['global_pcm_and_bounded_waveform', '全局精确 PCM 与有界波形近重复检索'],
        ]
      );
    dd.append(
      element(
        'p',
        '净减少表示去重后实际少发布的片段。零减少表示本快照所用策略未剔除样本；跨编码、剪辑重传的检出能力取决于各波采用的策略。',
        'caption'
      )
    );
  }

  function waves(el, data, region, search = '') {
    el.replaceChildren();
    const v = data.regions[region];
    if (!v) return;
    const searchText = String(search).trim().toLowerCase();
    const matches = (v.by_wave || [])
      .filter((w) => w.wave.toLowerCase().includes(searchText))
      .slice()
      .sort((a, b) => b.wave.localeCompare(a.wave));
    const upstream = new Map((v.upstream?.waves_detail || []).map((w) => [w.wave, w]));
    const models = new Map((v.models?.by_wave || []).map((w) => [w.wave, w]));
    const shards = new Map((v.shards || []).map((s) => [s.wave_id, s]));
    el.append(
      element('p', (searchText ? '匹配 ' : '共 ') + count(matches.length) + ' 个正式波次。', 'caption')
    );
    for (const w of matches) {
      const s = w.stages,
        u = upstream.get(w.wave),
        m = models.get(w.wave),
        shard = shards.get(w.wave);
      const block = element('details', null, 'wave');
      block.append(
        element(
          'summary',
          w.wave +
            '　原料 ' +
            time(s.raw.seconds, 'h') +
            ' h　→　正式 ' +
            time(s.published.seconds, 'h') +
            ' h　·　' +
            count(s.published.count) +
            ' 条　·　产率 ' +
            pct(s.published.seconds, s.raw.seconds)
        )
      );
      block.addEventListener('toggle', () => {
        if (!block.open || block.children.length > 1) return;
        const content = element('div');
        const grid = element('dl', null, 'wave-grid');
        for (const [title, val] of [
          ['原始来源', count(s.raw.count) + ' 条'],
          ['录音窗口', count(u?.records) + ' 个'],
          ['空窗口', count((w.normalized_recording_status || {}).empty || 0) + ' 个'],
          ['发布分片', shard?.id || m?.shard_id || emptyCell],
          ['分片净时长', time(shard?.seconds, 'h') + ' h'],
          ['分片条数', count(shard?.count)],
        ]) {
          const pair = element('div');
          pair.append(element('dt', title), element('dd', val, 'evidence'));
          grid.append(pair);
        }
        content.append(grid);
        cascade(content, s, w.losses, 'h');
        if (u) {
          const reasonDetail = detail(content, '未成片原因与录音窗口');
          const breakdown = {};
          for (const [key, frames] of Object.entries(u.frames || {})) {
            if (key !== 'cut') breakdown[key] = { hours: frames / 24000 / 3600 };
          }
          const uncutHours = Object.values(breakdown).reduce((total, x) => total + x.hours, 0);
          uncut(reasonDetail, { uncut_hours: uncutHours, exclusive_uncut: breakdown }, s.raw.seconds, 'h');
          reasonDetail.append(
            element(
              'p',
              count(u.records) + ' 个录音窗口中有 ' + count(u.missing_vad_records) + ' 个未留下 VAD 观察。',
              'caption'
            )
          );
        }
        observations(
          detail(content, '该波次 DNSMOS 拒收标记，可重合'),
          '音质拒收',
          w.nonexclusive_reasons || {},
          w.losses.quality,
          'h',
          qualityFlags
        );
        if (m?.groups) routes(detail(content, '该波次方言模型路径'), region, m.groups, s.quality_pass, 'h');
        const provenance = detail(content, '查看发布分片及核算依据');
        for (const [title, value] of [
          ['分片清单', shard?.path],
          ['分片 SHA-256', shard?.manifest_sha256 || m?.shard_manifest_sha256],
          ['片段清单', m?.data],
          ['片段清单 SHA-256', m?.all_segments_sha256],
          ['波次汇总', w.summary],
          ['录音窗口', u?.recordings],
        ]) {
          if (!value) continue;
          const line = element('p', null, 'evidence');
          line.append(title + '　', element('code', value));
          provenance.append(line);
        }
        block.append(content);
      });
      el.append(block);
    }
  }

  window.YieldMetrics = Object.freeze({ metrics, waves });
})();
