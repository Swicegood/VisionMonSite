(() => {
  const byId = id => document.getElementById(id);
  const zoom = byId('zoom');
  const tiles = new Map();
  const alerts = new Map();
  function listen() {
    const socket = new WebSocket((location.protocol === 'https:' ? 'wss:' : 'ws:') +
      '//' + location.host + '/ws/monitor-alerts/');
    socket.onmessage = ({data}) => {
      const {index, status} = JSON.parse(data);
      alerts.set(index, {status, until: Date.now()+120000});
      update();
    };
    socket.onclose = () => setTimeout(listen, 10000);
  }
  const label = value => value[0].toUpperCase() + value.slice(1);
  const age = seconds => seconds == null ? 'Unknown' : seconds < 120 ? seconds + 's ago'
    : seconds < 3600 ? Math.floor(seconds/60) + 'm ago' : seconds < 86400 ?
      Math.floor(seconds/3600) + 'h ago' : Math.floor(seconds/86400) + 'd ago';

  function node(tag, text = '', cls = '') {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    return el;
  }

  function tile(feed) {
    const card = node('article');
    card.dataset.index = feed.index;
    const heading = node('div', '', 'rowline');
    const tag = node('span', '', 'tag');
    heading.append(node('strong', feed.name), tag);
    const button = node('button', '', 'screen');
    button.setAttribute('aria-label', 'Enlarge ' + feed.name);
    const footer = node('footer');
    const history = node('a', 'Composite ↗');
    history.href = '/get_composite_image/' + encodeURIComponent(feed.name) + '/';
    history.target = '_blank';
    history.rel = 'noopener';
    const time = node('span');
    footer.append(time, history);
    card.append(heading, button, footer);
    byId('feeds').append(card);
    button.onclick = () => {
      zoom.querySelector('img').src = button.querySelector('img').src;
      zoom.querySelector('h2').textContent = feed.name;
      zoom.showModal();
    };
    return {card, tag, button, time, history};
  }

  function draw(feeds, clock) {
    const groups = new Map();
    function add(title, name, state) {
      if (!groups.has(title)) groups.set(title, []);
      const line = node('div', '', 'rowline');
      line.dataset.state = state;
      line.append(node('span', name), node('span', label(state), 'tag'));
      groups.get(title).push(line);
    }
    for (const f of feeds) {
      if (!tiles.has(f.index)) tiles.set(f.index, tile(f));
      const t = tiles.get(f.index);
      const alert = alerts.get(f.index);
      const signal = alert && alert.until > Date.now() ? alert.status : null;
      const useActivity = f.activity && f.category === 'Scene';
      t.card.dataset.state = useActivity ? f.activity : f.state;
      t.tag.textContent = useActivity ? label(f.activity) : f.category + ' · ' + label(f.state);
      if (signal) {
        t.tag.textContent += ' · ' + label(signal);
        add('Alerts', f.name, signal);
      }
      if (f.activity) add('Activity', f.name, f.activity);
      t.time.textContent = 'Frame ' + age(f.age) + (f.analyzed == null ? '' : ' · Analysis ' + age(f.analyzed));
      t.history.hidden = !f.frame;
      if (!f.frame) {
        t.button.disabled = true;
        t.button.textContent = 'No fresh preview';
        t.frame = null;
      } else if (f.frame !== t.frame) {
        t.frame = f.frame;
        t.button.disabled = true;
        const image = new Image();
        image.alt = f.name;
        image.onload = () => {
          if (t.frame !== f.frame) return;
          t.button.replaceChildren(image);
          t.button.disabled = false;
        };
        image.onerror = () => {
          if (t.frame !== f.frame) return;
          t.button.textContent = 'Preview unavailable';
          t.frame = null;
        };
        t.button.textContent = 'Loading…';
        image.src = '/monitor/preview/' + f.index + '/?t=' + encodeURIComponent(f.frame);
      }
      add(f.category, f.name, f.state);
      if (f.sensor) add('Recent sensor hits', f.name, 'hit');
    }
    const panel = byId('detections');
    panel.replaceChildren();
    for (const title of ['Alerts','People','Curtain','Activity','Recent sensor hits','Analysis','Scene','Feed']) {
      if (groups.has(title)) panel.append(node('h3', title), ...groups.get(title));
      else if (title === 'Recent sensor hits') panel.append(node('h3', title), node('span', 'None reported'));
    }
    byId('summary').textContent = feeds.filter(f => f.frame).length + ' of ' + feeds.length +
      ' feeds fresh · ' + clock + ' ET';
  }

  let active = false;
  async function update() {
    if (document.hidden || active) return;
    active = true;
    try {
      const response = await fetch('/monitor/status/', {cache:'no-store',signal:AbortSignal.timeout(5000)});
      if (!response.ok) throw Error();
      const data = await response.json();
      draw(data.feeds, data.time);
    } catch {
      byId('summary').textContent = 'Monitor disconnected · Retrying…';
      byId('detections').textContent = 'Status unavailable';
      for (const t of tiles.values()) {
        t.card.dataset.state = 'offline';
        t.tag.textContent = 'Offline';
        t.time.textContent = 'Last update unavailable';
        t.button.disabled = true;
        t.button.textContent = 'No fresh preview';
        t.history.hidden = true;
        t.frame = null;
      }
    } finally { active = false; }
  }
  byId('closeZoom').onclick = () => zoom.close();
  document.addEventListener('visibilitychange', update);
  update();
  listen();
  setInterval(update, 2000);
})();
