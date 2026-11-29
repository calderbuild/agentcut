const API_BASE = '/api';

async function checkHealth() {
  try {
    const resp = await fetch(`${API_BASE}/health`);
    if (!resp.ok) return false;
    const data = await resp.json().catch(() => null);
    return Boolean(data && data.status === 'ok');
  } catch {
    return false;
  }
}

async function createJob(request) {
  const resp = await fetch(`${API_BASE}/create`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(request),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    const msg = err.detail ? (Array.isArray(err.detail) ? err.detail.map(e => e.msg).join('; ') : err.detail) : 'Request failed';
    throw new Error(msg);
  }
  return (await resp.json()).job_id;
}

function watchJob(jobId, onEvent) {
  const eventSource = new EventSource(`${API_BASE}/stream/${jobId}`);
  let received = 0;
  let stopped = false;
  let pollTimer = null;

  function clearPollTimer() {
    if (pollTimer !== null && typeof clearTimeout === 'function') {
      clearTimeout(pollTimer);
    }
    pollTimer = null;
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    clearPollTimer();
    eventSource.close();
  }

  function schedulePoll(delayMs) {
    if (stopped) return;
    clearPollTimer();
    pollTimer = setTimeout(() => {
      pollTimer = null;
      return pollStatus();
    }, delayMs);
  }

  function receive(event) {
    if (stopped) return;
    if (event.stage === 'done') {
      stop();
    } else {
      received++;
    }
    onEvent(event);
  }

  async function pollStatus() {
    if (stopped) return;
    let snapshot;
    try {
      const response = await fetch(`${API_BASE}/status/${jobId}`);
      if (stopped) return;
      if (response.status === 404) {
        receive({stage: 'done', message: 'Job not found', progress: 0, data: {status: 'failed'}});
        return;
      }
      if (!response.ok) throw new Error(response.statusText);
      snapshot = await response.json();
      if (stopped) return;
    } catch {
      schedulePoll(3000);
      return;
    }

    // Status contains the whole event history, including the SSE prefix.
    const events = Array.isArray(snapshot.events) ? snapshot.events : [];
    for (const event of events.slice(received)) {
      if (stopped) return;
      receive(event);
    }
    if (snapshot.status === 'completed' || snapshot.status === 'failed') {
      receive({
        stage: 'done',
        message: snapshot.status === 'completed' ? 'Pipeline finished' : `Failed: ${snapshot.error}`,
        progress: snapshot.progress,
        data: {status: snapshot.status, output_path: snapshot.output_path},
      });
    } else {
      schedulePoll(2000);
    }
  }

  eventSource.onmessage = ({data}) => {
    if (stopped) return;
    let event;
    try {
      event = JSON.parse(data);
    } catch {
      return;
    }
    receive(event);
  };
  eventSource.onerror = () => {
    if (stopped) return;
    eventSource.close();
    schedulePoll(2000);
  };

  return stop;
}
