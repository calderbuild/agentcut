const API_BASE = '/api';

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

  function receive(event) {
    onEvent(event);
    if (event.stage !== 'done') received++;
  }

  async function pollStatus() {
    let snapshot;
    try {
      const response = await fetch(`${API_BASE}/status/${jobId}`);
      if (response.status === 404) {
        receive({stage: 'done', message: 'Job not found', progress: 0, data: {status: 'failed'}});
        return;
      }
      if (!response.ok) throw new Error(response.statusText);
      snapshot = await response.json();
    } catch {
      setTimeout(pollStatus, 3000);
      return;
    }

    // Status contains the whole event history, including the SSE prefix.
    for (const event of snapshot.events.slice(received)) receive(event);
    if (snapshot.status === 'completed' || snapshot.status === 'failed') {
      receive({
        stage: 'done',
        message: snapshot.status === 'completed' ? 'Pipeline finished' : `Failed: ${snapshot.error}`,
        progress: snapshot.progress,
        data: {status: snapshot.status, output_path: snapshot.output_path},
      });
    } else {
      setTimeout(pollStatus, 2000);
    }
  }

  eventSource.onmessage = ({data}) => {
    const event = JSON.parse(data);
    if (event.stage === 'done') eventSource.close();
    receive(event);
  };
  eventSource.onerror = () => {
    eventSource.close();
    setTimeout(pollStatus, 2000);
  };
}
