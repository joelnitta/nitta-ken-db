// Show the "Keep this name even though it is not in PPG or WFO" box only where the
// form has just stopped on a name (forms.py marks the box with data-name-stopped) or
// the box is already ticked, so it does not add clutter during normal data entry.
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll(".field-confirm_not_in_ppg").forEach(function (row) {
    var box = row.querySelector("input[type=checkbox]");
    if (!(box && (box.checked || box.dataset.nameStopped))) row.style.display = "none";
  });
});
