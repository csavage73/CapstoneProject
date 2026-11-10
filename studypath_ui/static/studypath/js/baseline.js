/* Baseline exam screen.
   #baseline-data holds the questions (never the answers) and the seconds left, both decided
   by the server. Each pick is saved right away so the student can leave and resume; the
   finish form also sends every answer in case one of those saves didn't get through. */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var data = JSON.parse($('baseline-data').textContent);
  var qs = data.questions;
  var form = $('bx-form'), confirmBox = $('bx-confirm');
  var csrf = form.querySelector('[name="csrfmiddlewaretoken"]').value;
  var LETTERS = 'ABCDEFGH';
  var sections = [];
  qs.forEach(function (q) { if (sections.indexOf(q.section) === -1) sections.push(q.section); });

  var i = 0, finishing = false, saveSeq = 0;
  for (var k = 0; k < qs.length; k++) { if (qs[k].selected === null) { i = k; break; } }

  function answered() { return qs.filter(function (q) { return q.selected !== null; }).length; }

  function render() {
    var q = qs[i];
    $('bx-head').textContent = 'Question ' + (i + 1) + ' of ' + qs.length +
      ' · Section ' + (sections.indexOf(q.section) + 1) + ' of ' + sections.length;
    $('bx-type').textContent = q.section;
    // Passages are HTML from the question bank (paragraphs and data tables), so they're inserted
    // as HTML; everything the student or browser supplies is still set as text.
    var p = q.passage && data.passages[q.passage], passageBox = $('bx-passage');
    passageBox.hidden = !p;
    if (p && passageBox.dataset.id !== String(q.passage)) {
      passageBox.dataset.id = q.passage; passageBox.open = true;
      $('bx-ptitle').textContent = p.title;
      $('bx-pbody').innerHTML = p.content;
    }
    $('bx-text').textContent = q.text;
    var box = $('bx-choices');
    box.textContent = '';
    q.choices.forEach(function (c, n) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'choice';
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(q.selected === c.id));
      var ltr = document.createElement('span');
      ltr.className = 'ltr';
      ltr.textContent = LETTERS[n];
      b.appendChild(ltr);
      b.appendChild(document.createTextNode(c.text));
      b.addEventListener('click', function () { choose(q, c.id); });
      box.appendChild(b);
    });
    $('bx-back').disabled = i === 0;
    $('bx-next').textContent = i === qs.length - 1 ? 'Finish' : 'Next';
    var done = answered();
    $('bx-prog').style.width = (100 * done / qs.length) + '%';
    $('bx-count').textContent = done + ' of ' + qs.length + ' answered';
  }

  function go(n) {
    i = n;
    $('bx-save').textContent = '';
    render();
    $('bx-main').scrollTop = 0;
    $('bx-text').focus({ preventScroll: true });
  }

  function choose(q, choiceId) {
    if (finishing || q.selected === choiceId) return;
    q.selected = choiceId;
    render();
    $('bx-choices').querySelector('[aria-checked="true"]').focus();  // render() replaced the buttons
    var seq = ++saveSeq;
    $('bx-save').textContent = 'Saving…';
    fetch(data.urls.answer, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify({ question_id: q.id, choice_id: choiceId })
    }).then(function (r) {
      if (r.status === 409) { finish(); return; }  // the server says time is up
      if (!r.ok) throw new Error(String(r.status));
      if (seq === saveSeq) $('bx-save').textContent = 'Saved';
    }).catch(function () {
      if (seq === saveSeq) $('bx-save').textContent = "Couldn't save just now. Your answer will still be sent when you finish.";
    });
  }

  function openConfirm() {
    var left = qs.length - answered();
    $('bx-confirm-msg').textContent = (left
      ? 'You have ' + left + ' unanswered question' + (left === 1 ? '' : 's') + '. Unanswered questions count as wrong. '
      : 'You answered every question. ') + "You can't change answers after you finish.";
    confirmBox.hidden = false;
    $('bx-keep').focus();
  }
  function closeConfirm() { confirmBox.hidden = true; $('bx-next').focus(); }

  function finish() {
    if (finishing) return;
    finishing = true;
    var answers = {};
    qs.forEach(function (q) { answers[q.id] = q.selected; });
    $('bx-answers').value = JSON.stringify(answers);
    form.submit();
  }

  $('bx-back').addEventListener('click', function () { if (i > 0) go(i - 1); });
  $('bx-next').addEventListener('click', function () { if (i < qs.length - 1) go(i + 1); else openConfirm(); });
  $('bx-end').addEventListener('click', openConfirm);
  $('bx-keep').addEventListener('click', closeConfirm);
  $('bx-finish').addEventListener('click', finish);
  document.addEventListener('keydown', function (e) {
    if (!confirmBox.hidden) { if (e.key === 'Escape') closeConfirm(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var n = LETTERS.indexOf(e.key.toUpperCase());
    if (e.key.length === 1 && n !== -1 && n < qs[i].choices.length) choose(qs[i], qs[i].choices[n].id);
  });

  // ---- timer (counts down from the server's figure, so the browser clock doesn't matter)
  var end = performance.now() + data.seconds_left * 1000, timer = $('bx-timer');
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function tick() {
    var left = Math.max(0, Math.ceil((end - performance.now()) / 1000));
    var h = Math.floor(left / 3600), m = Math.floor(left % 3600 / 60), s = left % 60;
    $('bx-time').textContent = (h ? h + ':' + pad(m) : m) + ':' + pad(s);
    timer.classList.toggle('bx-low', left <= 300);
    if (left === 0) finish();
  }
  tick();
  setInterval(tick, 500);

  render();
})();
