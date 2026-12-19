(function () {
  var q = document.getElementById('q');
  if (!q) return;
  var rows = document.getElementsByTagName('a'), list = [];
  for (var i = 0; i < rows.length; i++) if (rows[i].className.indexOf('pkg') > -1) list.push(rows[i]);
  q.onkeyup = q.oninput = function () {
    var v = q.value.toLowerCase();
    for (var i = 0; i < list.length; i++) list[i].style.display = list[i].getAttribute('data-s').indexOf(v) > -1 ? '' : 'none';
    var secs = document.getElementsByTagName('div');
    for (var j = 0; j < secs.length; j++) {
      if (secs[j].className !== 'sec') continue;
      var any = false, r = secs[j].getElementsByTagName('a');
      for (var k = 0; k < r.length; k++) if (r[k].style.display !== 'none') any = true;
      secs[j].style.display = any ? '' : 'none';
    }
  };
})();
