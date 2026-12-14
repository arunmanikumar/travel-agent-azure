import { Component, ElementRef, ViewChild, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { ChatMessage, ChatService } from './chat.service';

// Minimal, dependency-free markdown: escape HTML first, then bold, italic and bullets.
// Angular also sanitizes [innerHTML], so this stays safe.
function renderMarkdown(text: string): string {
  const escaped = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  return escaped
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    .replace(/^\s*[-•]\s+(.*)$/gm, '&bull; $1')
    .replace(/\n/g, '<br>');
}

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [FormsModule],
  template: `
    <main class="shell">
      <header>
        <h1>Travel planner</h1>
        <button class="ghost" (click)="reset()" [disabled]="busy()">New session</button>
      </header>

      <section class="thread" #thread>
        @if (messages().length === 0) {
          <p class="hint">
            Try: <em>Book a business trip for 1 person from Chicago to San Francisco on
            January 20 2027 for 3 days with budget $3000</em>
          </p>
        }
        @for (m of messages(); track $index) {
          <article class="msg" [class.user]="m.role === 'user'" [class.error]="m.error">
            <div class="body" [innerHTML]="html(m.text)"></div>
            @if (m.meta) {
              <footer class="meta">
                <span>{{ m.meta.steps }} steps</span>
                @if (m.meta.tools.length) {
                  <span>tools: {{ m.meta.tools.join(', ') }}</span>
                }
                @if (m.meta.blocked) {
                  <span class="warn">blocked: {{ m.meta.reason }}</span>
                } @else {
                  <span [class.ok]="m.meta.validationPassed" [class.warn]="!m.meta.validationPassed">
                    {{ m.meta.validationPassed ? 'validation passed' : 'validation failed' }}
                  </span>
                }
              </footer>
            }
          </article>
        }
        @if (busy()) {
          <article class="msg working">Working on it. The agents can take up to a minute.</article>
        }
      </section>

      <form class="composer" (ngSubmit)="send()">
        <textarea
          name="draft"
          [(ngModel)]="draft"
          rows="2"
          placeholder="Describe your trip"
          [disabled]="busy()"
          (keydown.enter)="onEnter($event)"
        ></textarea>
        @if (busy()) {
          <button type="button" class="ghost" (click)="cancel()">Cancel</button>
        } @else {
          <button type="submit" [disabled]="!draft.trim()">Send</button>
        }
      </form>
    </main>
  `,
  styles: [`
    :host { display: block; font-family: system-ui, sans-serif; color: #1c1f24; }
    .shell { max-width: 760px; margin: 0 auto; padding: 16px; display: flex; flex-direction: column; height: 100vh; box-sizing: border-box; }
    header { display: flex; justify-content: space-between; align-items: center; }
    h1 { font-size: 20px; margin: 0; }
    .thread { flex: 1; overflow-y: auto; padding: 12px 0; display: flex; flex-direction: column; gap: 10px; }
    .hint { color: #5b6470; }
    .msg { background: #f2f4f7; border-radius: 10px; padding: 10px 14px; max-width: 90%; align-self: flex-start; }
    .msg.user { background: #dbe8ff; align-self: flex-end; }
    .msg.error { background: #fde8e8; }
    .msg.working { color: #5b6470; font-style: italic; }
    .meta { display: flex; gap: 12px; flex-wrap: wrap; margin-top: 8px; font-size: 12px; color: #5b6470; }
    .ok { color: #1a7f37; } .warn { color: #b54708; }
    .composer { display: flex; gap: 8px; align-items: flex-end; }
    textarea { flex: 1; padding: 10px; border: 1px solid #c8ced6; border-radius: 8px; font: inherit; resize: vertical; }
    button { padding: 10px 18px; border: 0; border-radius: 8px; background: #1f5fd1; color: #fff; font: inherit; cursor: pointer; }
    button:disabled { opacity: .5; cursor: default; }
    button.ghost { background: transparent; color: #1f5fd1; border: 1px solid #1f5fd1; }
  `],
})
export class AppComponent {
  private chat = inject(ChatService);
  @ViewChild('thread') thread?: ElementRef<HTMLElement>;

  messages = signal<ChatMessage[]>([]);
  busy = signal(false);
  draft = '';
  private inflight?: Subscription;

  html(text: string): string {
    return renderMarkdown(text);
  }

  onEnter(event: Event): void {
    const e = event as KeyboardEvent;
    if (!e.shiftKey) {
      e.preventDefault();
      this.send();
    }
  }

  send(): void {
    const text = this.draft.trim();
    if (!text || this.busy()) return;
    this.messages.update((m) => [...m, { role: 'user', text }]);
    this.draft = '';
    this.busy.set(true);
    this.scroll();

    this.inflight = this.chat.send(text).subscribe({
      next: (r) => {
        this.messages.update((m) => [
          ...m,
          {
            role: 'agent',
            text: r.response,
            meta: {
              steps: r.steps,
              tools: r.tools_called,
              validationPassed: r.validation_passed,
              blocked: r.blocked,
              reason: r.blocked_reason,
            },
          },
        ]);
        this.busy.set(false);
        this.scroll();
      },
      error: (err) => {
        const detail = err?.status ? `Request failed (HTTP ${err.status}).` : 'Request failed or timed out.';
        this.messages.update((m) => [...m, { role: 'agent', text: detail, error: true }]);
        this.busy.set(false);
        this.scroll();
      },
    });
  }

  cancel(): void {
    this.inflight?.unsubscribe();
    this.busy.set(false);
    this.messages.update((m) => [...m, { role: 'agent', text: 'Request cancelled.', error: true }]);
  }

  reset(): void {
    this.chat.newSession();
    this.messages.set([]);
  }

  private scroll(): void {
    setTimeout(() => {
      const el = this.thread?.nativeElement;
      if (el) el.scrollTop = el.scrollHeight;
    });
  }
}
