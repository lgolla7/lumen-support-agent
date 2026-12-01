const ACCOUNTS = [
  ["Priya Shah", "priya@example.com", "1234", "Basic, active"],
  ["Marcus Lee", "marcus@example.com", "2468", "Plus, active, $60 refunded this year"],
  ["Dana Ortiz", "dana@example.com", "1357", "Business, active"],
  ["Sam Okafor", "sam@example.com", "9999", "Plus, suspended"],
];

const PROMPTS = [
  "My internet was down for two days. I'm marcus@example.com, PIN 2468. Can I get a credit?",
  "The light on my router keeps blinking amber.",
  "I'm dana@example.com, PIN 1357. What's my uptime guarantee?",
  "Do you sell mobile phone plans?",
];

export function EmptyState({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="empty">
      <h1>How can we help with your connection?</h1>
      <p className="empty-lede">
        Ask in text or switch to voice. Refunds and account changes need the account email and PIN.
      </p>
      <div className="empty-prompts">
        {PROMPTS.map((p) => (
          <button key={p} className="prompt" onClick={() => onPick(p)}>
            {p}
          </button>
        ))}
      </div>
      <details className="demo-accounts">
        <summary>Demo accounts</summary>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Email</th>
              <th>PIN</th>
              <th>Plan</th>
            </tr>
          </thead>
          <tbody>
            {ACCOUNTS.map(([n, e, p, t]) => (
              <tr key={e}>
                <td>{n}</td>
                <td>{e}</td>
                <td>{p}</td>
                <td>{t}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
