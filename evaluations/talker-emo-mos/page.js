const $ = (s) => document.querySelector(s);
const scales = {
  naturalness: ['很机械', '不自然', '一般', '较自然', '很自然'],
  intensity: ['无', '轻微', '中等', '较强', '很强'],
  similarity: ['完全不像', '不太像', '不确定', '较像', '同一人'],
};
const help = {
  naturalness: '只评语调、停顿、节奏和声音质感。情绪平静也可以很自然。',
  emotion: '按声音给你的第一印象选一项。',
  intensity: '评价刚才听到的情绪。低沉、轻声也可能表达很强的情感。',
  similarity: '现在请听参考音，再对照评测音频。忽略说话内容、语速和情绪的变化。',
  pronunciation: '请按听感判断错读、吞字或异常重复。没听出明确错误就选“无错误”，不必猜原句。',
};
const phases = { naturalness: '01　初听感受', similarity: '02　说话人对照', pronunciation: '03　发音听辨' };
let draft = {},
  built = false,
  fields = [];
function el(name, text, parent) {
  const node = document.createElement(name);
  node.textContent = text;
  parent.append(node);
  return node;
}
function draw(view) {
  fields = view.step.fields;
  $('#phase').textContent = phases[fields[0].id];
  for (const field of fields) {
    const box = el('fieldset', '', $('#questions'));
    const [prompt, sentence] = field.label.split('｜');
    el('legend', prompt, box);
    if (sentence) el('blockquote', sentence, box);
    const name = field.id;
    if (help[name]) el('p', help[name], box);
    if (field.kind === 'text') {
      const input = el('textarea', '', box);
      input.rows = 2;
      input.name = name;
      input.maxLength = field.limit;
      input.setAttribute('aria-label', prompt);
      input.placeholder = '例如，开头有个音重复了两次';
      input.oninput = () => {
        draft[name] = input.value;
        workbench.saveDraft({ ...draft });
      };
      continue;
    }
    const row = el('div', '', box);
    row.className = 'row' + (name === 'emotion' ? ' choices' : name === 'pronunciation' ? ' dual' : '');
    const scale = field.kind === 'scale';
    (scale ? scales[name] : field.options).forEach((label, i) => {
      const wrap = el('label', '', row),
        input = el('input', '', wrap),
        span = el('span', '', wrap);
      const value = scale ? field.min + i : label;
      input.type = 'radio';
      input.name = name;
      input.value = String(value);
      if (scale) el('b', String(value), span);
      span.append(document.createTextNode(label));
      input.onchange = () => {
        draft[name] = value;
        workbench.saveDraft({ ...draft });
      };
    });
  }
  built = true;
}
workbench.onView((view) => {
  if (!built) draw(view);
  draft = { ...view.draft };
  document.querySelectorAll('fieldset').forEach((x) => (x.disabled = !view.ready));
  document.querySelectorAll('input').forEach((x) => (x.checked = String(draft[x.name]) === x.value));
  const note = $('textarea');
  if (note && note.value !== (draft.note ?? '')) note.value = draft.note ?? '';
  const count = fields.filter((f) => !f.optional);
  $('#status').textContent = view.ready
    ? '已选 ' + count.filter((f) => draft[f.id] !== undefined).length + ' / ' + count.length
    : '听完本步音频后可评分';
});
