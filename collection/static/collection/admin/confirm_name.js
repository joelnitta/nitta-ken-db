// Show the "Keep this name even though it is not in PPG or WFO" box only where the
// form has just stopped on a name (or the box is already ticked), so it does not
// add clutter during normal data entry.
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll(".field-confirm_not_in_ppg").forEach(function (row) {
    var box = row.querySelector("input[type=checkbox]");
    var scope = row.closest(".inline-related") || row.closest("fieldset") || document;
    var stopped = Array.prototype.some.call(scope.querySelectorAll(".errorlist"), function (el) {
      return el.textContent.indexOf("not in PPG or WFO") !== -1;
    });
    if (!stopped && !(box && box.checked)) row.style.display = "none";
  });
});
