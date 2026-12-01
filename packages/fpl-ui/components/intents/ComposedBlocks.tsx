'use client';

/**
 * ComposedBlocks — a composed card's blocks, drawn with the shared card blocks. Each reader checks the props
 * it needs and returns null when they are not there; a block this UI does not know, or cannot read, shows its
 * `fallback_text`, never a blank. Written numbers are the server's `display`; `value` only sets geometry.
 */
import type { ReactNode } from 'react';
import FootNote from '@/components/blocks/FootNote';
import MatchBars from '@/components/blocks/MatchBars';
import MetricTitle from '@/components/blocks/MetricTitle';
import ProvenanceStamp from '@/components/blocks/ProvenanceStamp';
import ShotMap, { SHOT_STYLE, type Shot } from '@/components/blocks/ShotMap';
import StatGrid from '@/components/blocks/StatGrid';
import { barScale } from '@/components/blocks/tones';
import type { ComposedBlock, Formatted } from '@/lib/composed-card';
import { useHiddenShotTypes } from '@/lib/card-view';
import { useSharedImage } from '@/lib/chat-ask';
import { useT } from '@/lib/i18n/LocaleProvider';
import { useShotLegend } from '@/lib/shot-legend';
import CardTable from './CardTable';

type Props = Record<string, unknown>;

const isRecord = (v: unknown): v is Props => typeof v === 'object' && v !== null && !Array.isArray(v);
const isText = (v: unknown): v is string => typeof v === 'string';
const isNumber = (v: unknown): v is Formatted => isRecord(v) && typeof v.value === 'number' && isText(v.display);
const records = (v: unknown): Props[] | null => (Array.isArray(v) && v.every(isRecord) ? v : null);

function statGrid(props: Props): ReactNode {
  const stats = records(props.stats);
  if (!stats?.length || !stats.every((s) => isText(s.label) && isNumber(s.value))) return null;
  const columns = isNumber(props.columns) && props.columns.value === 1 ? 1 : 3;
  return (
    <StatGrid
      columns={columns}
      stats={stats.map((s) => ({ label: s.label as string, value: (s.value as Formatted).display }))}
    />
  );
}

function ComposedShotMap({ shots, label }: { shots: Shot[]; label: string }) {
  const legend = useShotLegend();
  // View state only: hiding a type changes what is drawn, never a number, and never reaches the server.
  const [hidden, toggle] = useHiddenShotTypes();
  const sharedImage = useSharedImage();
  return (
    <ShotMap
      shots={shots}
      frame="attack"
      label={label}
      legend={legend}
      hidden={hidden}
      onToggle={sharedImage ? undefined : toggle}
    />
  );
}

function ShotMapBlock({ rows, label }: { rows: Props[]; label: string }) {
  const t = useT();
  const shots: Shot[] = rows.map((shot) => ({
    x: (shot.x as Formatted).value,
    y: (shot.y as Formatted).value,
    xg: (shot.xg as Formatted).value,
    outcome: shot.outcome as Shot['outcome'],
    tip: [
      String(shot.player ?? ''),
      [
        isNumber(shot.minute) ? `${shot.minute.display}'` : null,
        shot.opponent_short ? t('sm.tip.vs', { opp: String(shot.opponent_short) }) : null,
        `${(shot.xg as Formatted).display} ${t('sm.xg')}`,
        String(shot.outcome_label ?? ''),
      ]
        .filter(Boolean)
        .join(' · '),
    ],
  }));
  return <ComposedShotMap shots={shots} label={label} />;
}

function shotMap(props: Props): ReactNode {
  const rows = records(props.shots);
  if (!rows || !isText(props.label)) return null;
  const readable = rows.every(
    (s) => isNumber(s.x) && isNumber(s.y) && isNumber(s.xg) && isText(s.outcome) && s.outcome in SHOT_STYLE,
  );
  return readable ? <ShotMapBlock rows={rows} label={props.label} /> : null;
}

/** A match the figures stand on. Any other has no bar: it is never drawn as a zero. */
const COVERED_STATES = ['covered', 'confirmed_zero'];
const STATES = [...COVERED_STATES, 'missing', 'pending'];

function matchBars(props: Props): ReactNode {
  const points = records(props.points);
  const readable = points?.every(
    (p) => isText(p.label) && isText(p.text) && isText(p.status) && STATES.includes(p.status) && isNumber(p.size),
  );
  if (!points?.length || !readable || !isText(props.label)) return null;
  const sizes = points.map((p) => (COVERED_STATES.includes(p.status as string) ? (p.size as Formatted).value : null));
  return (
    <div className="space-y-1">
      <MetricTitle label={props.label} />
      <MatchBars
        label={props.label}
        scaleMax={barScale(sizes)}
        tone="cyan"
        points={points.map((p, i) => ({
          label: p.label as string,
          sublabel: isText(p.gameweek) ? p.gameweek : undefined,
          text: p.text as string,
          size: sizes[i],
          status: p.status as string,
        }))}
      />
    </div>
  );
}

function statTable(props: Props): ReactNode {
  const { columns, rows } = props;
  if (!Array.isArray(columns) || !columns.every(isText) || !Array.isArray(rows) || rows.length === 0) return null;
  if (!rows.every((row) => Array.isArray(row) && row.every(isText))) return null;
  return (
    <CardTable
      columns={columns.map((header) => ({ header, align: 'left', kind: 'text' }))}
      rows={rows as string[][]}
    />
  );
}

function summaryLine(props: Props): ReactNode {
  return isText(props.text) && props.text !== '' ? (
    <p className="whitespace-pre-line leading-relaxed text-bf-text">{props.text}</p>
  ) : null;
}

function provenanceStamp(props: Props): ReactNode {
  const provenance = props.provenance;
  if (!isRecord(provenance) || !isText(provenance.label)) return null;
  const status = isText(provenance.status) ? provenance.status : undefined;
  return (
    <div className="[&>p]:mb-0">
      <ProvenanceStamp provenance={{ label: provenance.label, status }} />
    </div>
  );
}

const READERS: Record<string, (props: Props) => ReactNode> = {
  StatGrid: statGrid,
  ShotMap: shotMap,
  MatchBars: matchBars,
  StatTable: statTable,
  SummaryLine: summaryLine,
  ReadingSlot: summaryLine,
  ProvenanceStamp: provenanceStamp,
};

/** One block. The coverage line is its code-written `fallback_text`, so it needs no reader. */
export function ComposedBlockView({ block }: { block: ComposedBlock }) {
  if (block.id === 'CoverageLine') {
    return (
      <div data-testid="composed-coverage">
        <FootNote lines={[block.fallback_text]} />
      </div>
    );
  }
  const read = Object.prototype.hasOwnProperty.call(READERS, block.id) ? READERS[block.id] : undefined;
  const drawn = read && isRecord(block.props) ? read(block.props) : null;
  if (drawn != null) return <>{drawn}</>;
  return (
    <p data-testid="composed-fallback" data-block={block.id} className="whitespace-pre-line leading-relaxed text-bf-text">
      {block.fallback_text}
    </p>
  );
}
