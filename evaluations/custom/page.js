const field = document.querySelector('fieldset');
const output = document.querySelector('output');
const labels = ['贴近耳边', '在身边', '几步远', '房间另一头', '远处'];
const buttons = labels.map((label, i) => {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.onclick = () => {
    select(i + 1);
    workbench.saveDraft({ distance: i + 1 });
  };
  document.querySelector('.scale').append(button);
  return button;
});
function select(score) {
  buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(i + 1 === score)));
  output.textContent = score ? '当前选择 · ' + labels[score - 1] : '按第一印象选择距离';
}
workbench.onView(({ ready, draft }) => {
  field.disabled = !ready;
  select(draft.distance);
  if (!ready) output.textContent = '听完上方音频后选择距离';
});
