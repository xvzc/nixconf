// What the mod keeps in $.state: the agent's identity and the session's title,
// so a reload of the mod's code keeps the same agent and name; the messages it
// sent and waits on; and the IDs of the messages it already announced and read.
declare module 'claude-code' {
  interface PluginState {
    'agent-mesh': {
      identity: { agent_id: string; started_at: number; pid?: number }
      // The session's title and the session it is of, so a reload keeps it.
      title: { session: string; text: string }
      // Sent messages by ID. `run` is the daemon's run at sending; `settled` is
      // the first outcome, which is the only one that counts.
      pending: Record<
        string,
        {
          to: string
          writtenAt: number
          run: string
          settled?: { outcome: 'delivered' } | { outcome: 'undeliverable'; reason: string }
        }
      >
      // The last 500 received text IDs the agent read.
      handled: string[]
      // The last 500 received text IDs the agent was told about.
      notified: string[]
      // The last 500 sent texts whose `read` receipt has not come, with their target.
      sent: { id: string; to: string }[]
    }
  }
}
