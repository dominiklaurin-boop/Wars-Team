(() => {
  const box = document.getElementById('war-push');
  if (!box) return;
  const opt = box.querySelector('[data-opt]');
  const test = box.querySelector('[data-test]');
  const status = box.querySelector('[role=status]');
  const report = (message) => { status.textContent = message; };
  if (!('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window)) {
    opt.hidden = true;
    const apple = /iPhone|iPad|iPod/.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    report(apple
      ? 'Sur iPhone ou iPad, ajoute Wars Team à l’écran d’accueil depuis Safari, puis ouvre cette icône.'
      : 'Les notifications ne sont pas disponibles dans ce navigateur. Essaie Chrome sur ton téléphone.');
    return;
  }

  let registration;
  let current;
  let applicationServerKey;
  let active = false;
  function controls(busy = false) {
    opt.disabled = test.disabled = busy;
    opt.textContent = active ? 'Désactiver sur cet appareil' : 'Activer sur cet appareil';
    test.hidden = !active;
  }
  async function call(action, sub) {
    const response = await fetch('/war-push/device', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': box.dataset.csrf},
      body: JSON.stringify({...sub.toJSON(), action})
    });
    if (!response.ok) {
      const error = new Error('not complete');
      error.status = response.status;
      throw error;
    }
    return response.json();
  }

  controls(true);
  (async () => {
    try {
      await navigator.serviceWorker.register('/mobile-sw.js');
      registration = await Promise.race([navigator.serviceWorker.ready,
        new Promise((_, reject) => setTimeout(reject, 8000))]);
      const response = await fetch('/war-push/key');
      if (!response.ok) throw new Error('no key');
      const {publicKey} = await response.json();
      applicationServerKey = Uint8Array.from(atob(publicKey.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
      current = await registration.pushManager.getSubscription();
      if (current) active = (await call('status', current)).active;
      report(active ? 'Alertes activées sur cet appareil.' : 'Alertes désactivées sur cet appareil.');
      controls();
    } catch {
      report('Impossible de vérifier les alertes. Recharge la page ou reconnecte-toi.');
    }
  })();

  opt.addEventListener('click', async () => {
    if (!registration) return;
    controls(true);
    try {
      if (active) {
        await call('stop', current);
        active = false;
        try { await current.unsubscribe(); current = null; } catch {}
        report('Alertes désactivées sur cet appareil.');
      } else {
        if (Notification.permission === 'denied') {
          report('Notifications non autorisées. Tu peux changer cette permission dans les réglages du téléphone.');
          return;
        }
        if (!current) {
          current = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey});
        }
        await call('subscribe', current);
        active = true;
        report('Alertes activées sur cet appareil.');
      }
    } catch (e) {
      report(Notification.permission === 'denied' ? 'Notifications non autorisées dans les réglages du téléphone.'
        : e.status === 429 ? 'Limite d’appareils atteinte pour ce compte.'
        : e.status === 409 ? 'Cet appareil est déjà associé à un autre compte Wars Team.'
        : 'Le changement n’a pas été confirmé. Réessaie dans un instant.');
    } finally {
      controls();
    }
  });

  test.addEventListener('click', async () => {
    if (!active) return;
    controls(true);
    try {
      await call('test', current);
      report('Test envoyé. Vérifie tes notifications.');
    } catch (e) {
      report(e.status === 429 ? 'Attends quelques secondes avant de renvoyer un test.'
        : 'Le test n’a pas pu être envoyé. Recharge la page et vérifie l’activation.');
    } finally {
      controls();
    }
  });
})();
