import { dedupParts } from './dedup-core.js';
const dedup = (messages) => {
  if (process.env.GENIE_DEDUP_ENABLED === '0') return;
  try {
    dedupParts(messages);
  } catch {
  }
};
export default {
  id: 'genie-dedup',
  server: async () => ({
    'experimental.chat.messages.transform': async (_input, output) => dedup(output?.messages),
  }),
  async setup(ctx) {
    await ctx.session.hook('context', async (event) => dedup(event?.messages));
  },
};
