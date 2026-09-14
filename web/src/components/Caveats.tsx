/** Caveats travel with the data. These are the definitions a published number
 *  has to carry, not footnotes to be discovered later. */
export function Caveats({ notes }: { notes: string[] }) {
  if (!notes?.length) return null;
  return (
    <div className="banner">
      <h3>Read these before quoting a number</h3>
      <ul>{notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
    </div>
  );
}
