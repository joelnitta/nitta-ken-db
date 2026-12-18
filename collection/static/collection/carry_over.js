'use strict';
// "Save and add next": highlight the fields copied from the previous specimen until they are changed.
document.addEventListener('DOMContentLoaded', () => {
  const banner = document.getElementById('nk-carried');
  if (!banner) return;
  banner.dataset.fields.split(',').forEach(name => {
    const field = document.getElementById('id_' + name);
    if (!field || field.value === '') return;
    const mark = field.closest('.related-widget-wrapper') || field;
    mark.classList.add('nk-copied');
    if (name === 'record_number') mark.classList.add('nk-copied-number');
    const clear = () => mark.classList.remove('nk-copied', 'nk-copied-number');
    field.addEventListener('input', clear);
    field.addEventListener('change', clear);
  });
});
