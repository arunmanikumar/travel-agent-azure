import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, timeout } from 'rxjs';
import { API_URL } from './config';

export interface ChatResponse {
  response: string;
  session_id: string;
  steps: number;
  tools_called: string[];
  validation_passed: boolean;
  blocked: boolean;
  blocked_reason: string | null;
}

export interface ChatMessage {
  role: 'user' | 'agent';
  text: string;
  meta?: {
    steps: number;
    tools: string[];
    validationPassed: boolean;
    blocked: boolean;
    reason: string | null;
  };
  error?: boolean;
}

// The API only accepts letters, digits, underscore and dash (it becomes a Cosmos DB document id).
function newSessionId(): string {
  return 'web-' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
}

@Injectable({ providedIn: 'root' })
export class ChatService {
  private http = inject(HttpClient);
  sessionId = newSessionId();

  // Unsubscribing from the returned observable cancels the HTTP request.
  send(message: string): Observable<ChatResponse> {
    return this.http
      .post<ChatResponse>(`${API_URL}/chat`, { message, session_id: this.sessionId })
      .pipe(timeout(120_000));
  }

  newSession(): void {
    this.sessionId = newSessionId();
  }
}
