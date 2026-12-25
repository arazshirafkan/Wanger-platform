import { type PointerEvent, useState } from "react";

import { useLanguage } from "./i18n.tsx";

const WIDTH = 720;
const HEIGHT = 200;
const PAD = { top: 12, bottom: 24, left: 44, right: 12 };

export function niceMax(value: number): number {
  if (value <= 4) return 4;
  const power = 10 ** Math.floor(Math.log10(value));
  return [1, 2, 4, 5, 10].map((step) => step * power).find((step) => step >= value) ?? value;
}

/** One series over days. Time runs left to right in both languages; the table under it holds every value. */
export function DayLine({ title, points }: { title: string; points: { day: string; value: number }[] }) {
  const { t, num, date } = useLanguage();
  const [at, setAt] = useState<number | null>(null);
  if (points.length === 0) return null;
  const max = niceMax(Math.max(...points.map((point) => point.value)));
  const x = (index: number) => PAD.left + (index * (WIDTH - PAD.left - PAD.right)) / Math.max(1, points.length - 1);
  const y = (value: number) => HEIGHT - PAD.bottom - (value * (HEIGHT - PAD.top - PAD.bottom)) / max;
  const line = points.map((point, index) => `${index ? "L" : "M"}${x(index).toFixed(1)} ${y(point.value).toFixed(1)}`).join("");
  const chosen = at === null ? undefined : points[at];

  function move(event: PointerEvent<SVGSVGElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const position = ((event.clientX - box.left) / box.width) * WIDTH;
    const step = (WIDTH - PAD.left - PAD.right) / Math.max(1, points.length - 1);
    setAt(Math.min(points.length - 1, Math.max(0, Math.round((position - PAD.left) / step))));
  }

  return (
    <figure className="chart">
      <figcaption>
        <span>{title}</span>
        <span className="readout" aria-live="polite">
          {chosen && (
            <>
              <strong>{num(chosen.value)}</strong> {date(chosen.day)}
            </>
          )}
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        role="img"
        aria-label={title}
        tabIndex={0}
        onPointerMove={move}
        onPointerLeave={() => setAt(null)}
        onBlur={() => setAt(null)}
        onKeyDown={(event) => {
          const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
          if (!step) return;
          event.preventDefault();
          setAt((old) => Math.min(points.length - 1, Math.max(0, (old ?? points.length) + step)));
        }}
      >
        {[0, max / 2, max].map((tick) => (
          <g key={tick}>
            <line className="grid" x1={PAD.left} x2={WIDTH - PAD.right} y1={y(tick)} y2={y(tick)} />
            <text x={PAD.left - 8} y={y(tick) + 4} textAnchor="end">
              {num(tick)}
            </text>
          </g>
        ))}
        <text x={PAD.left} y={HEIGHT - 6}>
          {date(points[0]!.day)}
        </text>
        {points.length > 1 && (
          <text x={WIDTH - PAD.right} y={HEIGHT - 6} textAnchor="end">
            {date(points.at(-1)!.day)}
          </text>
        )}
        <path className="wash" d={`${line}L${x(points.length - 1)} ${y(0)}L${x(0)} ${y(0)}Z`} />
        <path className="series" d={line} />
        {chosen && at !== null && (
          <>
            <line className="crosshair" x1={x(at)} x2={x(at)} y1={PAD.top} y2={HEIGHT - PAD.bottom} />
            <circle className="dot" cx={x(at)} cy={y(chosen.value)} r={5} />
          </>
        )}
      </svg>
      <details className="fold">
        <summary>{t("جدول مقدارها", "Table of values")}</summary>
        <div className="scroll" tabIndex={0} role="group">
          <table>
            <tbody>
              {points.toReversed().map((point) => (
                <tr key={point.day}>
                  <th scope="row">{date(point.day)}</th>
                  <td className="end">{num(point.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
