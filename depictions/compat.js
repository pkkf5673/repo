/* shows green/red box depending on the iOS version of the device (ES5, old Safari friendly) */
(function () {
  var el = document.getElementById('compat');
  if (!el) return;
  var m = /OS (\d+)[_.](\d+)(?:[_.](\d+))?/.exec(navigator.userAgent);
  if (!m || !/iP(hone|ad|od)/.test(navigator.userAgent)) return;
  function num(v) { var p = String(v).split('.'); return parseInt(p[0], 10) * 10000 + (parseInt(p[1] || 0, 10)) * 100 + (parseInt(p[2] || 0, 10)); }
  var cur = num(m[1] + '.' + m[2] + '.' + (m[3] || 0)), ver = m[1] + '.' + m[2] + (m[3] ? '.' + m[3] : '');
  var min = el.getAttribute('data-min'), max = el.getAttribute('data-max'), ok = true;
  if (min && cur < num(min)) ok = false;
  if (max) {
    if (max.charAt(0) === '<') { if (cur >= num(max.slice(1))) ok = false; }
    else if (cur >= num(max) + 100 && String(max).split('.').length < 3) { ok = false; }
    else if (cur > num(max) && String(max).split('.').length >= 3) { ok = false; }
  }
  el.className += ok ? ' ok' : ' bad';
  el.innerHTML = (ok ? 'Compatible with your iOS ' : 'Not compatible with your iOS ') + ver + ' &mdash; ' + el.innerHTML.replace(/^Requires /, 'requires ');
})();
