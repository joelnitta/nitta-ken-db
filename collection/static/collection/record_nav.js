'use strict';
// Previous / next on the specimen data-entry page: ask before leaving with unsaved changes.
document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('specimen_form');
  const links = document.querySelectorAll('.nk-record-nav a[data-confirm]');
  if (!form || !links.length) return;
  let changed = false;
  form.addEventListener('input', () => { changed = true; });
  form.addEventListener('change', () => { changed = true; });
  links.forEach(link => link.addEventListener('click', event => {
    if (changed && !window.confirm(link.dataset.confirm)) event.preventDefault();
  }));
});
