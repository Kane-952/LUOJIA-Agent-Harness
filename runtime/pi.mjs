import { readFileSync } from 'node:fs';
import { Agent } from '@earendil-works/pi-agent-core';
import { streamSimple } from '@earendil-works/pi-ai/api/openai-completions';

try {
  const { system, payload } = JSON.parse(readFileSync(0, 'utf8'));
  const model = {
    id: process.env.PI_MODEL, name: process.env.PI_MODEL, api: 'openai-completions',
    provider: 'luojia', baseUrl: process.env.PI_BASE_URL, input: ['text'], reasoning: false,
    contextWindow: 65536, maxTokens: 2048, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    compat: { supportsDeveloperRole: false, supportsStore: false, maxTokensField: 'max_tokens' },
  };
  const agent = new Agent({ streamFn: streamSimple, getApiKey: () => process.env.PI_API_KEY,
    initialState: { model, tools: [], thinkingLevel: 'off', systemPrompt: system } });
  await agent.prompt(JSON.stringify(payload));
  const answer = agent.state.messages.at(-1);
  if (answer?.role === 'assistant' && ['stop', 'length'].includes(answer.stopReason)) {
    process.stdout.write(answer.content.filter(p => p.type === 'text').map(p => p.text).join(''));
  } else {
    const status = /\b(401|403|408|429|5\d\d)\b/.exec(answer?.errorMessage ?? '')?.[1];
    process.stderr.write(status ? 'provider_' + status : 'provider_failure');
    process.exitCode = 1;
  }
} catch {
  process.stderr.write('bridge_failure');
  process.exitCode = 1;
}
