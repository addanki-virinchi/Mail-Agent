const thread = document.querySelector('#thread');
const form = document.querySelector('#message');
const input = form.elements.instruction;
const suggestions = JSON.parse(document.querySelector('#suggestions').textContent);
let current;
let token = '';
let editing = false;
let busy = false;

function add(parent, tag, text, cls = '') {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = cls;
  parent.append(element);
  return element;
}

function bubble(text, mine = false) {
  return add(thread, 'article', text, mine ? 'bubble mine' : 'bubble');
}

function choice(parent, label, action) {
  const button = add(parent, 'button', label);
  button.type = 'button';
  button.onclick = action;
}

function clearChoices() {
  thread.querySelectorAll('.choices').forEach(el => el.remove());
}

function suggest(kind) {
  clearChoices();
  token = '';
  editing = false;
  current = suggestions.find(item => !item.skipped && (!kind || item.kind === kind));
  if (!current) {
    bubble('No more suggestions in this batch. Open Inbox to select another conversation.');
    return;
  }
  const card = bubble('');
  add(card, 'small', current.kind === 'reply' ? 'REPLY TO REVIEW' : 'FOLLOW-UP DUE');
  add(card, 'strong', current.subject);
  add(card, 'small', current.contact);
  if (current.summary) add(card, 'p', current.summary);
  add(card, 'p', current.kind === 'reply' ? 'Shall I show you the draft?' : 'Shall I draft a follow-up?');
  const actions = add(card, 'div', '', 'choices');
  choice(actions, current.kind === 'reply' ? 'Show draft' : 'Draft follow-up', () => submit('Yes'));
  choice(actions, 'Skip', () => submit('Skip'));
  choice(actions, 'Pause', () => submit('Pause'));
}

function proposal(data) {
  clearChoices();
  token = data.token;
  const draft = data.proposal;
  const card = bubble('');
  add(card, 'strong', draft.subject);
  add(card, 'small', draft.contact);
  const pause = draft.action === 'hold';
  if (!pause) add(card, 'div', draft.text, 'letter');
  if (draft.pdf) add(card, 'b', '📎 Resume.pdf');
  const live = draft.action === 'send live reply' || draft.revision.startsWith('live:');
  add(card, 'p', pause ? 'Pause this conversation?' : live ? 'Send this to the address above?' : 'Send this to your test inbox?');
  const actions = add(card, 'div', '', 'choices');
  choice(actions, pause ? 'Confirm pause' : live ? 'Send' : 'Send test', () => submit('OK'));
  if (!pause) choice(actions, 'Edit', () => {
    editing = true;
    input.value = draft.text;
    input.rows = 5;
    input.focus();
    actions.remove();
    bubble('Edit the message below and tap ↑ to preview it again.');
  });
  choice(actions, 'Skip', () => submit('Skip'));
  input.placeholder = 'Say OK, skip, or ask for changes…';
}

async function watch(id, card) {
  for (let attempt = 0; attempt < 20; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 12000));
    try {
      const response = await fetch('/chat/status/' + encodeURIComponent(id));
      const status = await response.json();
      if (status.state !== 'queued') {
        card.textContent = status.result || status.state;
        return;
      }
    } catch { break; }
  }
  card.textContent = 'Check Recent activity for the latest status.';
}

async function submit(text) {
  if (!text.trim() || busy) return;
  text = text.trim();
  const yes = /^(yes|ok(ay)?|send( it)?|go ahead|approve)([ ,]+(please|send( it)?|go ahead))?[.!]?$/i.test(text);
  const skip = /^(skip|no|later|cancel)$/i.test(text);
  if (!token && /how many|what.*pending|what.*attention/i.test(text)) {
    bubble(text, true);
    bubble(Array.from(document.querySelectorAll('.totals a')).map(link => link.innerText.trim()).join(' · '));
    input.value = '';
    thread.scrollTop = thread.scrollHeight;
    return;
  }
  if (!token && !editing && /^(show|list|find|follow up with|hold |called |pause .+)/i.test(text)) {
    input.value = text;
    form.submit();
    return;
  }
  input.value = '';
  if (text !== 'Review draft') bubble(text, true);
  if (!token && skip) {
    if (current) current.skipped = true;
    suggest();
    thread.scrollTop = thread.scrollHeight;
    return;
  }
  if (!token && !current) {
    bubble('Choose a message in Inbox, or try “Show drafts”.');
    thread.scrollTop = thread.scrollHeight;
    return;
  }
  busy = true;
  const progress = bubble(yes && token ? 'Checking your approval…' : 'Working on it…');
  thread.scrollTop = thread.scrollHeight;
  try {
    const body = new URLSearchParams({
      csrf: form.elements.csrf.value, token, mid: current.mid,
      edit: editing ? 'exact' : '',
      message: !token && yes ? 'Follow up politely with one specific question.' : text
    });
    const response = await fetch('/chat', {method: 'POST', body});
    if (response.redirected) { location.assign(response.url); return; }
    const data = await response.json();
    progress.remove();
    editing = false;
    input.rows = 1;
    if (data.proposal) proposal(data);
    if (data.answer) {
      const card = bubble(data.answer);
      if (data.command) watch(data.command, card);
    }
    if (data.skip) {
      current.skipped = true;
      input.placeholder = 'Ask about your mail…';
      suggest();
    }
  } catch {
    progress.textContent = 'Couldn’t confirm the result. Check Recent activity before trying again.';
  } finally {
    busy = false;
    thread.scrollTop = thread.scrollHeight;
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  submit(input.value);
});
input.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && !editing) {
    event.preventDefault();
    submit(input.value);
  }
});
suggest();
if (current?.kind === 'reply') submit('Review draft');

