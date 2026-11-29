/**
 * MetricTitle — a statistic's name and its unit, said once: "Goles · por partido".
 *
 * Shared card block: props are data, no question logic. A block draws the strings it is given; sizes arrive as
 * numbers and only set geometry. It never reads a figure out of a string, picks wording or looks at which
 * question was asked.
 */
export default function MetricTitle({ label, unit }: { label: string; unit?: string }) {
  return (
    <h4 className="text-[12px] font-extrabold uppercase tracking-wide text-bf-cyan">
      {label} {unit != null && <span className="text-bf-gray">· {unit.toLowerCase()}</span>}
    </h4>
  );
}
