/* StudyPath dashboard
 *
 * The page draws itself from ONE JSON object (the "dashboard state"). The backend never
 * sends HTML for this page; it only sends the state described in DATA_CONTRACT.md.
 * Flow: first paint reads <script id="sp-dashboard"> -> render(state).
 * After every action the backend returns a fresh state and we call render(state) again.
 * All study logic (what unlocks, bonus sets, streaks, scores) lives on the server.
 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var CONFIG = JSON.parse($('sp-config').textContent);
  var state = JSON.parse($('sp-dashboard').textContent);

  var ICON = function (id) { return '<svg class="ico"><use href="#' + id + '"/></svg>'; };
  var MOODS = ['happy', 'confident', 'focused', 'calm', 'okay', 'tired', 'stressed', 'frustrated', 'discouraged'];
  var SECTION_DOT = { english: 'en', math: 'ma', reading: 're', science: 'sc' };
  var PATH_X = [-40, 44, -10, 30, -24];
  var WORDS = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine'];

  /* ---------------------------------------------------------------- helpers */
  function esc(s) { var d = document.createElement('div'); d.textContent = s == null ? '' : String(s); return d.innerHTML; }
  function fmtClock(sec) { var m = Math.floor(sec / 60), s = sec % 60; return m + ':' + (s < 10 ? '0' : '') + s; }
  function fmtMins(total) {
    var h = Math.floor(total / 60), m = total % 60;
    if (h && !m) return h + 'h';
    return (h ? h + 'h ' : '') + m + 'm';
  }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }
  function pct(n) { return Math.max(0, Math.min(100, n)); }

  function csrf() {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]*)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  function api(url, body) {
    var opts = { credentials: 'same-origin', headers: { 'Accept': 'application/json' } };
    if (body !== undefined) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['X-CSRFToken'] = csrf();
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }
  function sessionUrl(kind, id) { return CONFIG.urls[kind].replace('/0/', '/' + id + '/'); }

  var toastEl = $('toast'), toastTimer;
  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, 2600);
  }

  /* ----------------------------------------------------------------- render */
  function setMood(mood) {
    $('mface').setAttribute('href', '#dw-' + (MOODS.indexOf(mood) > -1 ? mood : 'happy'));
  }

  function renderPath(items) {
    var html = '', n = 0;
    if (!items.some(function (it) { return it.type === 'session' || (it.type === 'test' && it.status === 'active'); })) {
      /* Rest day: nothing to start, say so instead of showing an empty page. */
      html += '<li class="day-div today"><span>Rest day</span></li>';
    }
    items.forEach(function (it) {
      if (it.type === 'divider') {
        html += '<li class="day-div' + (it.today ? ' today' : '') + '"><span>' + esc(it.label) + '</span></li>';
      } else if (it.type === 'session') {
        var extra = it.kind === 'extra';
        var x = extra ? (n % 2 ? -34 : 34) : PATH_X[n % PATH_X.length];
        n++;
        var node, cls = 'pnode';
        if (it.status === 'current') {
          node = '<div class="start" aria-hidden="true">Start</div>' +
            '<button class="node current" type="button" data-session="' + esc(it.id) + '" aria-label="Start: ' +
            esc(it.title) + ', ' + esc(it.section_label || '') + ', ' + plural(it.minutes, 'minute', 'minutes') + '">' + ICON('i-star') + '</button>';
        } else if (it.status === 'done') {
          node = '<div class="node" aria-hidden="true">' + ICON('i-check') + '</div>';
        } else {
          cls += ' is-locked';
          node = '<div class="node locked" aria-hidden="true">' + ICON('i-lock') + '</div>';
        }
        var sub = extra ? 'Optional, counts toward today\'s goal'
          : '<i class="dot ' + (SECTION_DOT[it.section] || '') + '"></i> ' + esc(it.section_label || '') + ', ' + it.minutes + ' min';
        html += '<li class="' + cls + '" style="--x: ' + x + 'px">' + node +
          '<div class="plabel"><div class="ptitle">' + esc(it.title) + '</div><div class="psub">' + sub + '</div></div></li>';
      } else if (it.type === 'test') {
        var active = it.status === 'active';
        var done = it.status === 'done';
        var trophy = active
          ? '<button class="node chest active" type="button" id="nt-open-path" aria-haspopup="dialog" aria-controls="nt-dialog" aria-label="' +
            esc(it.title) + ', ' + esc(it.subtitle) + '">' + ICON('i-trophy') + '</button>'
          : done
            ? '<div class="node" aria-hidden="true">' + ICON('i-check') + '</div>'
            : '<div class="node chest locked" aria-hidden="true">' + ICON('i-trophy') + '</div>';
        html += '<li class="pnode' + (active ? '' : ' is-locked') + '" style="--x: 0px">' + trophy +
          '<div class="plabel"><div class="ptitle">' + esc(it.title) + '</div><div class="psub">' + esc(it.subtitle) + '</div></div></li>';
      }
    });
    $('path').innerHTML = html;
  }

  function renderStreak(s) {
    $('chip-streak-n').textContent = s.days;
    $('streak-num').textContent = plural(s.days, 'day streak', 'day streak');
    var names = [], row = '';
    s.week.forEach(function (d) {
      var cls = 'wd' + (d.state === 'done' ? ' done' : d.state === 'today' ? ' today' : d.state === 'planned' ? ' planned' : '');
      row += '<div class="' + cls + '"><span>' + esc(d.letter) + '</span><i>' + (d.state === 'done' ? ICON('i-check') : '') + '</i></div>';
      if (d.state === 'done') names.push(d.day + ' studied.');
      else if (d.state === 'rest') names.push(d.day + ' is a rest day.');
      else if (d.state === 'today') names.push(d.day + ' is today.');
      else if (d.state === 'planned') names.push(d.day + ' is a study day.');
    });
    $('week-row').innerHTML = row;
    $('week-row').setAttribute('aria-label', names.join(' '));
  }

  function renderGoal(t) {
    var done = Math.min(t.minutes_done, t.goal_minutes);
    $('goal-text').textContent = t.minutes_done + ' of ' + t.goal_minutes + ' minutes';
    var bar = $('goal-bar');
    bar.setAttribute('aria-valuemax', t.goal_minutes);
    bar.setAttribute('aria-valuenow', done);
    bar.firstElementChild.style.width = pct(Math.round(done / t.goal_minutes * 100)) + '%';
    var left = t.sessions_remaining, short = t.goal_minutes - t.minutes_done, note;
    if (t.goal_minutes === 0) note = 'Rest day. Enjoy it.';
    else if (left > 0) note = (WORDS[left] || left) + (left === 1 ? ' session' : ' sessions') + ' to go.';
    else if (short > 0) note = 'All sessions done. ' + plural(short, 'more minute', 'more minutes') + ' to hit your goal.';
    else note = 'Goal complete. Nice work today.';
    $('goal-note').textContent = note;
  }

  function renderWeek(w) {
    var total = w.minutes_planned + w.minutes_extra;
    $('wk-text').textContent = fmtMins(total) + ' of ' + (+(w.goal_minutes / 60).toFixed(2)) + ' hrs';
    var planned = pct(w.minutes_planned / w.goal_minutes * 100);
    var extra = pct(Math.min(w.minutes_extra / w.goal_minutes * 100, 100 - planned));
    $('wk-planned').style.width = planned + '%';
    $('wk-extra').style.width = extra + '%';
    $('wk-note').textContent = w.minutes_extra > 0
      ? 'Includes ' + w.minutes_extra + ' min of extra practice. Nice!'
      : 'Planned sessions only so far. Practice drills add extra time.';
  }

  function renderScore(s) {
    var span = s.scale_max - s.scale_min;
    var pos = function (v) { return (v - s.scale_min) / span * 100; };
    $('score-num').textContent = s.estimate;
    $('score-sub').textContent = s.label || 'Estimated score';
    $('score-range').setAttribute('aria-label', 'Your score of ' + s.estimate + ' on a scale of ' + s.scale_min + ' to ' +
      s.scale_max + '. Your target range is ' + s.target_low + ' to ' + s.target_high + '.');
    var band = $('score-band');
    band.style.left = pos(s.target_low) + '%';
    band.style.width = (pos(s.target_high) - pos(s.target_low)) + '%';
    $('score-mark').style.left = pos(s.estimate) + '%';
    $('score-min').textContent = s.scale_min;
    $('score-max').textContent = s.scale_max;
    $('score-target').textContent = 'Target ' + s.target_low + ' to ' + s.target_high;
    var gap = s.target_low - s.estimate;
    $('score-note').textContent = 'From ' + s.diagnostic_correct + ' of ' + s.diagnostic_total + ' correct on your diagnostic. ' +
      (gap > 0 ? plural(gap, 'point', 'points') + ' to the low end of your target' : 'You are in or above your target range') +
      (s.weakest_section ? ', and ' + s.weakest_section + ' has the most room to grow.' : '.');
  }

  function render(s) {
    state = s;
    var ex = s.exam;
    $('chip-days-n').textContent = plural(ex.days_left, 'day', 'days');
    $('banner-h').textContent = 'Hi ' + s.student.first_name + '! Your ' + ex.name + ' plan, this week';
    $('week-count').textContent = s.week.sessions_done + ' of ' + s.week.sessions_total + ' sessions done';

    renderPath(s.path);
    setMood(s.mascot.mood);
    $('mascot-msg').textContent = s.mascot.message;
    renderStreak(s.streak);
    renderGoal(s.today);
    renderWeek(s.week);

    $('cd-big').textContent = ex.days_left === 0 ? 'Exam day' : plural(ex.days_left, 'day', 'days');
    var dateLabel = new Date(ex.date + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'long', day: 'numeric', timeZone: 'UTC' });
    $('cd-small').textContent = 'until your ' + ex.name + ' on ' + dateLabel;

    if (s.next_test.done) {
      $('nt-big').textContent = 'Completed';
      $('nt-small').textContent = "This week's timed practice test is done.";
    } else {
      $('nt-big').textContent = s.next_test.label;
      $('nt-small').textContent = 'Next timed practice test, ' + fmtMins(s.next_test.duration_minutes);
    }
    renderNextTest(s.next_test);
    renderScore(s.score);
  }

  /* Keeps the "Next timed practice test" card's clickable/locked/done state in sync with
     is_today and done, in case a render happens (after finishing a session) while the card is
     on screen. The dialog itself only exists in the DOM when the server had real length
     options to offer. */
  var ntOpen = $('nt-open'), ntLock = $('nt-lock');
  function renderNextTest(nt) {
    if (!ntOpen) return;
    var clickable = nt.is_today && !nt.done && !!$('nt-dialog');
    ntOpen.disabled = !clickable;
    ntLock.hidden = clickable;
  }

  /* ----------------------------------------------- session (question) screen */
  var lesson = $('lesson');
  var L = { prog: $('l-prog'), count: $('l-count'), main: $('l-main'), foot: $('l-foot'), fb: $('l-fb'), btn: $('l-btn'),
    x: $('l-x'), time: $('l-time'), pbtn: $('l-pausebtn'), pause: $('l-pause') };
  var st = null, lastFocus = null;

  function updTime() { L.time.textContent = fmtClock(st.sec); }

  function openSession(id, trigger) {
    if (st) return;
    var btn = trigger;
    if (btn) btn.disabled = true;
    api(sessionUrl('start', id), {}).then(function (res) {
      var s = res.session;
      st = { id: s.id, kind: s.kind, heading: s.heading, qs: s.questions, passages: s.passages, i: 0, picked: null, checked: false,
        right: 0, results: [], sec: 0, paused: false, done: false, saving: false, savedState: null, savedSummary: null };
      lastFocus = btn;
      lesson.hidden = false; L.pause.hidden = true; L.pbtn.hidden = false;
      document.querySelector('.layout').inert = true;
      document.body.style.overflow = 'hidden';
      updTime();
      st.timer = setInterval(function () { if (!st.paused && !st.done) { st.sec++; updTime(); } }, 1000);
      renderQ();
    }).catch(function () {
      if (btn) btn.disabled = false;
      showToast('Could not start this session. Check your connection and try again.');
    });
  }

  function closeSession() {
    clearInterval(st.timer);
    L.main.inert = false; L.foot.inert = false;
    lesson.hidden = true;
    document.querySelector('.layout').inert = false;
    document.body.style.overflow = '';
    st = null;
  }
  function restoreFocus() {
    var el = lastFocus && document.body.contains(lastFocus) ? lastFocus : document.querySelector('.node.current');
    if (el) el.focus();
  }

  /* Save time to the server. finished=false banks the time and leaves the session open. */
  function save(finished) {
    return api(sessionUrl('complete', st.id), { seconds: st.sec, finished: finished });
  }

  function quit() {
    if (st.saving) return;
    st.saving = true;
    var sec = st.sec;
    var work = st.done ? Promise.resolve({ dashboard: st.savedState }) : save(false);
    work.then(function (res) {
      closeSession(); render(res.dashboard); restoreFocus();
      if (sec >= 5) showToast('Saved ' + fmtClock(sec) + ' of study time. Your circle is still open.');
    }).catch(function () {
      st.saving = false;
      showToast('Could not save your time. Check your connection and try again.');
    });
  }

  function setPause(on) {
    st.paused = on; L.pause.hidden = !on;
    L.main.inert = on; L.foot.inert = on;
    if (on) { $('l-ptime').textContent = 'Time so far: ' + fmtClock(st.sec) + '.'; $('l-resume').focus(); }
    else { var t = $('qtext') || $('done-h'); if (t) t.focus({ preventScroll: true }); }
  }

  function renderQ() {
    var q = st.qs[st.i], n = st.qs.length;
    st.picked = null; st.checked = false;
    L.prog.style.width = Math.round(st.i / n * 100) + '%';
    L.count.textContent = (st.i + 1) + ' of ' + n;
    L.foot.className = 'l-foot'; L.fb.innerHTML = '';
    L.btn.textContent = 'Check'; L.btn.disabled = true;
    var h = '<div class="l-wrap"><p class="l-head">' + esc(st.heading) + '</p>';
    /* passage HTML comes from the team's own question bank (trusted), so it is inserted as HTML */
    if (q.passage_id && st.passages[q.passage_id]) {
      h += '<details class="passage" open><summary>Passage and data</summary><div class="pbody">' + st.passages[q.passage_id] + '</div></details>';
    }
    h += '<span class="qtype">' + esc(q.type) + '</span><h2 class="qtext" id="qtext" tabindex="-1">' + esc(q.text) + '</h2>' +
      '<div class="choices" role="radiogroup" aria-labelledby="qtext">';
    q.choices.forEach(function (c) {
      h += '<button type="button" class="choice" role="radio" aria-checked="false" data-l="' + esc(c.label) + '"><span class="ltr">' +
        esc(c.label) + '</span><span>' + esc(c.text) + '</span></button>';
    });
    h += '</div></div>';
    L.main.innerHTML = h; L.main.scrollTop = 0;
    Array.prototype.forEach.call(L.main.querySelectorAll('.choice'), function (b) { b.addEventListener('click', function () { pick(b); }); });
    $('qtext').focus({ preventScroll: true });
  }

  function pick(b) {
    if (st.checked || st.checking) return;
    Array.prototype.forEach.call(L.main.querySelectorAll('.choice'), function (c) { c.setAttribute('aria-checked', String(c === b)); });
    st.picked = b.getAttribute('data-l'); L.btn.disabled = false;
  }

  function check() {
    var q = st.qs[st.i], picked = st.picked;
    st.checking = true; L.btn.disabled = true;
    api(sessionUrl('answer', st.id), { question_id: q.id, choice: picked }).then(function (res) {
      st.checking = false; st.checked = true;
      Array.prototype.forEach.call(L.main.querySelectorAll('.choice'), function (c) {
        c.disabled = true; var l = c.getAttribute('data-l');
        if (l === res.correct_choice) c.classList.add('right'); else if (l === picked) c.classList.add('wrong');
      });
      if (res.correct) st.right++;
      st.results.push({ q: q, picked: picked, ok: res.correct, correct_choice: res.correct_choice, explanation: res.explanation });
      L.foot.className = 'l-foot ' + (res.correct ? 'ok' : 'bad');
      L.fb.innerHTML = '<svg viewBox="0 0 100 100" aria-hidden="true"><use href="#' + (res.correct ? 'dw-confident' : 'dw-stressed') + '" width="100" height="100"/></svg>' +
        '<div><b>' + (res.correct ? 'Correct!' : 'Not quite. The answer is ' + esc(res.correct_choice) + '.') + '</b><span>' + esc(res.explanation) + '</span></div>';
      L.btn.textContent = st.i === st.qs.length - 1 ? 'Finish' : 'Continue';
      L.btn.disabled = false;
      L.prog.style.width = Math.round((st.i + 1) / st.qs.length * 100) + '%';
      L.btn.focus();
    }).catch(function () {
      st.checking = false; L.btn.disabled = false;
      showToast('Could not check that answer. Try again.');
    });
  }

  function next() { if (st.i < st.qs.length - 1) { st.i++; renderQ(); } else finish(); }

  function choiceText(q, l) {
    var c = q.choices.filter(function (x) { return x.label === l; })[0];
    return c ? l + '. ' + c.text : 'No answer';
  }

  function finish() {
    st.done = true; clearInterval(st.timer);
    L.btn.disabled = true;
    var n = st.qs.length, by = {};
    st.results.forEach(function (r) { var t = r.q.type; by[t] = by[t] || [0, 0]; by[t][1]++; if (r.ok) by[t][0]++; });
    var chips = Object.keys(by).map(function (t) {
      return '<span class="' + (by[t][0] < by[t][1] ? 'miss' : '') + '">' + esc(t) + ' ' + by[t][0] + '/' + by[t][1] + '</span>';
    }).join('');
    var msg = st.right === n ? 'A perfect set! Nice work.'
      : (st.kind === 'main' ? 'Missed questions go to your review session at the end of today.' : 'Keep going, every miss is a chance to learn.');
    var rev = '<details class="rev"><summary>Review my answers</summary>' + st.results.map(function (r) {
      return '<div class="ri ' + (r.ok ? 'ok' : 'bad') + '"><b>' + (r.ok ? 'Correct' : 'Missed') + ' &middot; ' + esc(r.q.type) + '</b><p>' + esc(r.q.text) + '</p>' +
        '<p>Your answer: ' + esc(choiceText(r.q, r.picked)) + '</p>' + (r.ok ? '' : '<p>Correct answer: ' + esc(choiceText(r.q, r.correct_choice)) + '</p>') +
        '<p class="exp">' + esc(r.explanation) + '</p></div>';
    }).join('') + '</details>';
    L.prog.style.width = '100%'; L.count.textContent = 'Done'; L.pbtn.hidden = true;
    L.foot.className = 'l-foot'; L.fb.innerHTML = ''; L.btn.textContent = 'Continue';
    L.main.innerHTML = '<div class="l-wrap l-done"><svg viewBox="0 0 100 100" aria-hidden="true"><use href="#dw-confident" width="100" height="100"/></svg>' +
      '<h2 id="done-h" tabindex="-1">Session complete!</h2><div class="big">' + st.right + ' of ' + n + ' correct</div>' +
      '<p class="tline">Time spent: ' + fmtClock(st.sec) + '. This is added to today\'s goal.</p>' +
      '<div class="types" aria-label="Results by question type">' + chips + '</div><p>' + msg + '</p>' + rev + '</div>';
    $('done-h').focus({ preventScroll: true });
    /* Save right away so closing the tab on this screen does not lose the session. */
    save(true).then(function (res) { st.savedState = res.dashboard; st.savedSummary = res.summary; L.btn.disabled = false; })
      .catch(function () { L.btn.disabled = false; /* Continue will retry the save */ });
  }

  L.btn.addEventListener('click', function () {
    if (st.saving) return;
    if (st.done) {
      st.saving = true;
      var work = st.savedState ? Promise.resolve({ dashboard: st.savedState, summary: st.savedSummary }) : save(true);
      work.then(function (res) {
        var mins = res.summary ? res.summary.session_minutes : Math.max(1, Math.round(st.sec / 60));
        closeSession(); render(res.dashboard); restoreFocus();
        showToast('Session logged. ' + plural(mins, 'minute', 'minutes') + ' of study time added.');
      }).catch(function () {
        st.saving = false;
        showToast('Could not save this session. Check your connection and try again.');
      });
      return;
    }
    if (!st.checked) { if (st.picked && !st.checking) check(); } else next();
  });
  L.x.addEventListener('click', function () { if (st) quit(); });
  L.pbtn.addEventListener('click', function () { setPause(true); });
  $('l-resume').addEventListener('click', function () { setPause(false); });
  $('l-endp').addEventListener('click', function () { if (st) quit(); });
  if (CONFIG.demo) {
    $('l-demo').addEventListener('click', function () { if (st && !st.done) { st.sec += 300; updTime(); } });
  } else {
    $('l-demo').remove();
  }
  document.addEventListener('keydown', function (e) {
    if (lesson.hidden || !st) return;
    if (e.key === 'Escape') { if (st.paused) setPause(false); else quit(); return; }
    if (st.done || st.checked || st.paused) return;
    var k = parseInt(e.key, 10);
    if (k >= 1 && k <= 4) { var cs = L.main.querySelectorAll('.choice'); if (cs[k - 1]) pick(cs[k - 1]); }
  });

  /* The practice test confirm pop-up and who last opened it (the orange card, or today's path
     trophy): declared here so the path's delegated click handler below can reach it, even
     though the pop-up's own open/cancel/Begin wiring is further down this file. */
  var ntDialog = $('nt-dialog'), lastNtTrigger = null;

  /* One click handler for every "Start" circle and today's practice-test trophy (both are
     re-created on each render). */
  $('path').addEventListener('click', function (e) {
    var b = e.target.closest('button.node.current');
    if (b) { openSession(b.getAttribute('data-session'), b); return; }
    var t = e.target.closest('#nt-open-path');
    if (t && ntDialog) { lastNtTrigger = t; ntDialog.showModal(); }
  });

  /* ACT Info pop-up (native <dialog>: Esc closes it and focus is trapped for us) */
  var info = $('act-info');
  $('act-info-btn').addEventListener('click', function () { info.showModal(); });
  $('act-info-x').addEventListener('click', function () { info.close(); });
  info.addEventListener('click', function (e) { if (e.target === info) info.close(); }); /* click on the dark backdrop */

  /* Weekly timed practice test confirm pop-up. Begin is a real form submit to the practice_test
     view (same one the Practice page and baseline start page use), so starting the test is
     handled entirely server-side; nothing here duplicates that logic. */
  if (ntOpen && ntDialog) {
    var ntForm = $('nt-form'), ntBegin = $('nt-begin');
    ntOpen.addEventListener('click', function () { lastNtTrigger = ntOpen; ntDialog.showModal(); });
    ntForm.addEventListener('change', function (e) { if (e.target.name === 'length') ntBegin.disabled = false; });
    $('nt-cancel').addEventListener('click', function () { ntDialog.close(); });
    $('nt-dialog-x').addEventListener('click', function () { ntDialog.close(); });
    ntDialog.addEventListener('click', function (e) { if (e.target === ntDialog) ntDialog.close(); }); /* click on the dark backdrop */
    ntDialog.addEventListener('close', function () {
      if (lastNtTrigger && !lastNtTrigger.disabled && document.body.contains(lastNtTrigger)) lastNtTrigger.focus();
    });
  }

  render(state);
})();
