/* ═══════════════════════════════════════════════════════════
   Единые выплывающие окна в стиле кассы (замена confirm/prompt/alert).
   Использование (во async-функциях):
     if (await uiConfirm('Оформить возврат?', {danger:true})) {...}
     var reason = await uiPrompt('Причина возврата:', '');   // null = отмена
     await uiAlert('Готово!');                                // или uiAlert(msg,{type:'error'})
   ═══════════════════════════════════════════════════════════ */
(function () {
  if (window.uiConfirm) return; // не переопределяем, если уже подключено

  var STYLE_ID = 'ui-dialogs-style';
  function injectStyle() {
    if (document.getElementById(STYLE_ID)) return;
    var css =
      '.uidlg-overlay{position:fixed;inset:0;background:rgba(0,0,0,.62);z-index:10000;' +
      'display:flex;align-items:center;justify-content:center;padding:16px;' +
      'opacity:0;transition:opacity .15s ease;font-family:"Segoe UI",sans-serif;}' +
      '.uidlg-overlay.show{opacity:1;}' +
      '.uidlg-box{background:#252525;color:#f0f0f0;border:1px solid #3a3a3a;' +
      'border-radius:14px;padding:22px 24px;width:min(92vw,380px);' +
      'box-shadow:0 18px 50px rgba(0,0,0,.5);text-align:center;' +
      'transform:translateY(10px) scale(.98);transition:transform .15s ease;}' +
      '.uidlg-overlay.show .uidlg-box{transform:none;}' +
      '.uidlg-title{font-size:19px;font-weight:700;margin-bottom:8px;}' +
      '.uidlg-msg{font-size:16px;line-height:1.45;color:#e2e2e2;white-space:pre-wrap;}' +
      '.uidlg-input{width:100%;font-size:22px;padding:12px;margin-top:14px;' +
      'text-align:center;border:1px solid #444;border-radius:9px;background:#1b1b1b;color:#fff;}' +
      '.uidlg-input:focus{outline:none;border-color:#007bff;}' +
      '.uidlg-btns{display:flex;gap:10px;margin-top:18px;}' +
      '.uidlg-btn{flex:1;border:none;border-radius:10px;padding:14px 10px;' +
      'font-size:16px;font-weight:700;cursor:pointer;color:#fff;transition:opacity .15s;}' +
      '.uidlg-btn:active{opacity:.78;}' +
      '.uidlg-ok{background:#28a745;}' +
      '.uidlg-ok.danger{background:#dc3545;}' +
      '.uidlg-cancel{background:#555;}' +
      '.uidlg-box.error .uidlg-title{color:#ff6b6b;}';
    var s = document.createElement('style');
    s.id = STYLE_ID;
    s.textContent = css;
    document.head.appendChild(s);
  }

  // mode: 'alert' | 'confirm' | 'prompt'
  function dialog(mode, message, opts) {
    injectStyle();
    opts = opts || {};
    return new Promise(function (resolve) {
      var overlay = document.createElement('div');
      overlay.className = 'uidlg-overlay';

      var box = document.createElement('div');
      box.className = 'uidlg-box' + (opts.type === 'error' ? ' error' : '');

      var title = opts.title ||
        (mode === 'alert' ? (opts.type === 'error' ? 'Ошибка' : 'Сообщение')
         : mode === 'confirm' ? 'Подтверждение' : 'Ввод');
      var html = '<div class="uidlg-title">' + title + '</div>' +
                 '<div class="uidlg-msg">' + message + '</div>';
      if (mode === 'prompt') {
        html += '<input class="uidlg-input" type="' + (opts.password ? 'password' : 'text') +
                '" inputmode="' + (opts.password ? 'numeric' : 'text') + '">';
      }
      var okText = opts.okText || (mode === 'confirm' ? 'Да' : mode === 'prompt' ? 'ОК' : 'ОК');
      var cancelText = opts.cancelText || 'Отмена';
      html += '<div class="uidlg-btns">';
      if (mode !== 'alert') {
        html += '<button class="uidlg-btn uidlg-cancel">' + cancelText + '</button>';
      }
      html += '<button class="uidlg-btn uidlg-ok' + (opts.danger ? ' danger' : '') + '">' + okText + '</button>';
      html += '</div>';
      box.innerHTML = html;
      overlay.appendChild(box);
      document.body.appendChild(overlay);
      requestAnimationFrame(function () { overlay.classList.add('show'); });

      var input = box.querySelector('.uidlg-input');
      if (input) {
        if (opts.default != null) input.value = opts.default;
        setTimeout(function () { input.focus(); input.select(); }, 30);
      }

      function close(result) {
        overlay.classList.remove('show');
        document.removeEventListener('keydown', onKey);
        setTimeout(function () {
          if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
          resolve(result);
        }, 150);
      }
      function onOk() {
        if (mode === 'prompt') close(input ? input.value : '');
        else if (mode === 'confirm') close(true);
        else close(true);
      }
      function onCancel() {
        if (mode === 'prompt') close(null);
        else if (mode === 'confirm') close(false);
        else close(true);
      }
      function onKey(e) {
        if (e.key === 'Enter') { e.preventDefault(); onOk(); }
        else if (e.key === 'Escape') { e.preventDefault(); onCancel(); }
      }

      box.querySelector('.uidlg-ok').addEventListener('click', onOk);
      var cancelBtn = box.querySelector('.uidlg-cancel');
      if (cancelBtn) cancelBtn.addEventListener('click', onCancel);
      overlay.addEventListener('click', function (e) { if (e.target === overlay) onCancel(); });
      document.addEventListener('keydown', onKey);
    });
  }

  window.uiAlert   = function (message, opts) { return dialog('alert', message, opts); };
  window.uiConfirm = function (message, opts) { return dialog('confirm', message, opts); };
  window.uiPrompt  = function (message, def, opts) {
    opts = opts || {};
    if (def != null) opts.default = def;
    return dialog('prompt', message, opts);
  };
})();
