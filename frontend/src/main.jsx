import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { containsIdentifier } from './privacy.js';
import './style.css';

const examples = [
  { topic: 'Expense ratio', symbol: '%', question: 'What is the expense ratio of HDFC Large Cap Fund Direct Growth?' },
  { topic: 'Minimum SIP', symbol: '₹', question: 'What is the minimum SIP for HDFC Flexi Cap Direct Plan Growth?' },
  { topic: 'ELSS lock-in', symbol: 'lock', question: 'What is the lock-in period for HDFC ELSS Tax Saver Fund Direct Plan Growth?' },
];
const privacyMessage = 'Remove personal information and enter your question again.';
const unavailableMessage = 'The FAQ service is unavailable.';

function Mark() {
  return <span className="mark" aria-hidden="true"><i /><i /><i /></span>;
}

function Welcome({ disabled, onAsk }) {
  return (
    <section className="welcome" aria-labelledby="welcome-title">
      <div className="intro">
        <div>
          <h1 id="welcome-title">Your mutual fund<br /><em>questions, answered.</em></h1>
          <p>Ask a factual question about HDFC Mutual Fund schemes.</p>
        </div>
        <div className="book-scene" aria-hidden="true">
          <div className="book"><div className="cover">
            <span className="book-rule" /><span className="cover-mark"><i /><i /><i /></span>
          </div><span className="ribbon" /></div>
        </div>
      </div>
      <h2 className="examples-heading">Try a question</h2>
      <div className="examples">
        {examples.map(({ topic, symbol, question }) => (
          <button key={topic} className="example" disabled={disabled} onClick={() => onAsk(question)}>
            <span className="example-top">
              <span className="topic-icon" aria-hidden="true">{symbol === 'lock' ? <i className="lock-icon" /> : symbol}</span>
              <span>{topic}</span><span className="diagonal" aria-hidden="true">↗</span>
            </span>
            <span className="example-question">{question}</span>
          </button>
        ))}
      </div>
    </section>
  );
}

function Turn({ question, answer }) {
  return (
    <article className="turn">
      <p className="question-bubble" aria-label="Your question">{question}</p>
      <div className="answer">
        <div className="answer-author"><Mark /> Fund Desk</div>
        <p className="answer-body">{answer.body}</p>
        <div className="source">
          <a href={answer.source_url} target="_blank" rel="noopener noreferrer">
            {answer.source_label} <span aria-hidden="true">↗</span>
          </a>
          <span>{answer.footer}</span>
        </div>
      </div>
    </article>
  );
}

function isAnswer(value) {
  if (!value || typeof value.body !== 'string' || !value.body.trim()
      || typeof value.source_label !== 'string' || !value.source_label.trim()
      || typeof value.footer !== 'string' || !/^Last updated from sources: \d{4}-\d{2}-\d{2}$/.test(value.footer)) return false;
  try {
    return new URL(value.source_url).protocol === 'https:';
  } catch {
    return false;
  }
}

function App() {
  const [readiness, setReadiness] = useState('checking');
  const [attempt, setAttempt] = useState(0);
  const [draft, setDraft] = useState('');
  const [turns, setTurns] = useState([]);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState('');
  const input = useRef(null);
  const feed = useRef(null);
  const activeRequest = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    async function check() {
      try {
        const response = await fetch('/api/readiness', { signal: controller.signal, cache: 'no-store' });
        const data = await response.json();
        if (!controller.signal.aborted) setReadiness(response.ok && data.ready === true ? 'ready' : 'unavailable');
      } catch {
        if (!controller.signal.aborted) setReadiness('unavailable');
      }
    }
    check();
    return () => controller.abort();
  }, [attempt]);

  useEffect(() => () => activeRequest.current?.abort(), []);
  useEffect(() => {
    if (turns.length && feed.current) feed.current.scrollTop = feed.current.scrollHeight;
  }, [turns]);

  async function submit(value) {
    if (readiness !== 'ready' || activeRequest.current) return;
    const question = value.trim();
    if (!question) return;
    if (containsIdentifier(question)) {
      setDraft('');
      setNotice(privacyMessage);
      input.current?.focus();
      return;
    }

    const controller = new AbortController();
    activeRequest.current = controller;
    setPending(true);
    setDraft(question);
    setNotice('');
    const scheme = turns.at(-1)?.answer.scheme_id;
    try {
      const response = await fetch('/ask', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(scheme ? { question, scheme_id: scheme } : { question }),
        signal: controller.signal, cache: 'no-store',
      });
      if (response.status === 422) {
        setDraft('');
        setNotice(privacyMessage);
        return;
      }
      if (!response.ok) throw new Error('Unavailable');
      const answer = await response.json();
      if (!isAnswer(answer)) throw new Error('Invalid answer');
      setTurns(previous => [...previous, { question, answer }]);
      setDraft('');
    } catch {
      if (!controller.signal.aborted) setReadiness('unavailable');
    } finally {
      activeRequest.current = null;
      if (!controller.signal.aborted) {
        setPending(false);
        input.current?.focus({ preventScroll: true });
      }
    }
  }

  const ready = readiness === 'ready';
  const stateText = { ready: 'Sources online', checking: 'Checking sources', unavailable: 'Sources offline' }[readiness];
  const feedback = readiness === 'unavailable' ? unavailableMessage
    : readiness === 'checking' ? 'Checking index availability…'
    : pending ? 'Checking the published sources…' : notice;

  return (
    <div className="shell">
      <header className="masthead">
        <div className="identity"><Mark /><strong>Fund Desk</strong><span className="product">Mutual fund FAQ</span></div>
        <span className="health"><i className={ready ? 'online' : ''} />{stateText}</span>
      </header>
      <main className="workspace">
        <div className="scroll-area" ref={feed}>
          {!turns.length ? <Welcome onAsk={submit} disabled={!ready || pending} /> :
            <section className="transcript" role="log" aria-label="Conversation" aria-live="polite" aria-relevant="additions">
              {turns.map((turn, i) => <Turn key={i} {...turn} />)}
            </section>}
        </div>
        <div className="dock">
          <div className="dock-inner">
            <div className="feedback" role="status" aria-live="polite">
              {feedback}
              {readiness === 'unavailable' && <button onClick={() => {
                setReadiness('checking'); setNotice(''); setAttempt(n => n + 1);
              }}>Reconnect</button>}
            </div>
            <form className="composer" onSubmit={e => { e.preventDefault(); submit(draft); }} autoComplete="off">
              <textarea ref={input} aria-label="Ask a question" aria-describedby="disclaimer"
                rows={1} value={draft} disabled={!ready} readOnly={pending}
                placeholder="Ask about a mutual fund scheme…"
                autoComplete="off" spellCheck={false} autoCorrect="off" autoCapitalize="sentences"
                onChange={e => { setDraft(e.target.value); setNotice(''); }}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                    e.preventDefault(); e.currentTarget.form.requestSubmit();
                  }
                }} />
              <button className="send" aria-label="Send question" disabled={!ready || pending || !draft.trim()}>
                {pending ? <span className="spinner" /> : <span aria-hidden="true">↑</span>}
              </button>
            </form>
            <p className="disclaimer" id="disclaimer"><i className="info-icon" aria-hidden="true">i</i>Facts-only. No investment advice.</p>
          </div>
        </div>
      </main>
    </div>
  );
}

createRoot(document.getElementById('root')).render(<App />);
