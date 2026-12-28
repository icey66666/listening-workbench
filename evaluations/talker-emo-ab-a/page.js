const $ = (s) => document.querySelector(s);
let options;
function draw(view) {
  const first = view.step.fields[0];
  const initial = first.id === 'clarity';
  $('#phase').textContent = initial ? '01　独立听完两段' : '02　比较情绪强弱';
  $('legend').textContent = first.label.includes('{{private:') ? '哪一段的情绪更强烈？' : first.label;
  $('p').textContent = initial
    ? '确认后再看要比较的情绪。'
    : '请留意语气、节奏和用力感。即使音量小，情绪也可能很强。';
  if (initial) options = first.options.map((label) => [label, { clarity: label }]);
  else {
    const [different, same, neither] = view.step.fields[1].options;
    options = view.tracks
      .filter((t) => t.role === 'candidate')
      .map((t) => [t.label + ' 更强', { stronger: t.id, relation: different }]);
    options.push(
      ['两段程度差不多', { stronger: 'tie', relation: same }],
      ['两段都没有这种情绪', { stronger: 'tie', relation: neither }]
    );
  }
  options.forEach(([label, answer], i) => {
    const wrap = document.createElement('label'),
      radio = document.createElement('input'),
      span = document.createElement('span');
    radio.type = 'radio';
    radio.name = 'comparison';
    radio.value = String(i);
    radio.onchange = () => {
      #status.textContent = '已选择，可确认';
      workbench.saveDraft({ ...answer });
    };
    span.textContent = label;
    wrap.append(radio, span);
    $('.row').append(wrap);
  });
}
workbench.onView((view) => {
  if (!options) draw(view);
  $('fieldset').disabled = !view.ready;
  const selected = options.findIndex(([, ans]) => Object.entries(ans).every(([k, v]) => view.draft[k] === v));
  document.querySelectorAll('input').forEach((radio, i) => (radio.checked = i === selected));
  $('#status').textContent = !view.ready ? '请查看上方播放或保存提示' : selected < 0 ? '请选择一项' : '已选择，可确认';
});
