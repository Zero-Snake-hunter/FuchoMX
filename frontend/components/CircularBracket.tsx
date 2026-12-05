import React from 'react';
import { View, Text, StyleSheet, ScrollView, useWindowDimensions } from 'react-native';
import TeamShield from './TeamShield';

export type BracketTeam = {
  id: string;
  name: string;
  short_name: string;
  shield_url: string;
  position: number;
};

export type BracketLeg = {
  leg: 'ida' | 'vuelta' | null;
  status: string;
  home_id: string;
  away_id: string;
  home_score: number | null;
  away_score: number | null;
  start_at: string | null;
};

export type BracketTie = {
  teams: BracketTeam[];
  legs: BracketLeg[];
  aggregate: number[] | null;
  winner_id: string | null;
  decided_by: string | null;
};

export type BracketRounds = {
  cuartos: (BracketTie | null)[];
  semis: (BracketTie | null)[];
  final: BracketTie | null;
  champion: BracketTeam | null;
};

const RED = '#E63946';
const LINE = '#2A2A2A';

// Ángulos en grados desde arriba, en sentido horario. Orden: izq 1, izq 2, der 1, der 2.
const OUTER_ANGLES = [[337.5, 292.5], [247.5, 202.5], [22.5, 67.5], [112.5, 157.5]];
const SEMI_ANGLES = [315, 225, 45, 135];
const FINAL_ANGLES = [270, 90];
const OUTER_R = 0.43;
const SEMI_R = 0.29;
const FINAL_R = 0.14;

type Point = { x: number; y: number };

function point(size: number, angle: number, radius: number): Point {
  const rad = (angle * Math.PI) / 180;
  return { x: size / 2 + Math.sin(rad) * radius * size, y: size / 2 - Math.cos(rad) * radius * size };
}

// Sin react-native-svg: cada línea es una View delgada girada sobre su centro.
const Line = ({ from, to, active }: { from: Point; to: Point; active: boolean }) => {
  const length = Math.hypot(to.x - from.x, to.y - from.y);
  const angle = Math.atan2(to.y - from.y, to.x - from.x);
  return (
    <View
      style={{
        position: 'absolute',
        left: (from.x + to.x) / 2 - length / 2,
        top: (from.y + to.y) / 2 - 1,
        width: length,
        height: 2,
        backgroundColor: active ? RED : LINE,
        transform: [{ rotate: `${angle}rad` }],
      }}
    />
  );
};

const Node = ({ at, size, team, winner, out }: {
  at: Point; size: number; team: BracketTeam | null; winner?: boolean; out?: boolean;
}) => (
  <View
    accessibilityLabel={team ? team.name : 'Por definir'}
    style={[
      s.node,
      { left: at.x - size / 2, top: at.y - size / 2, width: size, height: size, borderRadius: size / 2 },
      winner && s.nodeWinner,
      out && s.nodeOut,
    ]}
  >
    {team ? (
      <TeamShield shortName={team.short_name} shieldUrl={team.shield_url} style={{ width: size * 0.66, height: size * 0.66 }} />
    ) : (
      <Text style={s.unknown}>?</Text>
    )}
  </View>
);

const winnerOf = (tie: BracketTie | null): BracketTeam | null =>
  tie?.teams.find(t => t.id === tie.winner_id) ?? null;

const isOut = (tie: BracketTie | null, team: BracketTeam | null) =>
  !!tie?.winner_id && !!team && tie.winner_id !== team.id;

const advanced = (tie: BracketTie | null, team: BracketTeam | null) =>
  !!team && tie?.winner_id === team.id;

function Wheel({ rounds, size }: { rounds: BracketRounds; size: number }) {
  const outerSize = size * 0.135;
  const semiSize = size * 0.125;
  const finalSize = size * 0.12;
  const center = { x: size / 2, y: size / 2 };

  // Semifinalistas: los ganadores de cuartos (o los equipos de la semifinal ya cargada).
  const semiTeams = SEMI_ANGLES.map((_, i) => rounds.semis[Math.floor(i / 2)]?.teams[i % 2] ?? winnerOf(rounds.cuartos[i]));
  const finalists = FINAL_ANGLES.map((_, i) => rounds.final?.teams[i] ?? winnerOf(rounds.semis[i]));

  return (
    <View style={{ width: size, height: size, alignSelf: 'center' }}>
      {OUTER_ANGLES.map((angles, i) => angles.map((angle, j) => {
        const tie = rounds.cuartos[i];
        const team = tie?.teams.find(t => t.id === semiTeams[i]?.id) ?? null;
        const own = tie ? (team && j === 0 ? team : tie.teams.find(t => t.id !== team?.id) ?? null) : null;
        return (
          <Line key={`c${i}${j}`} from={point(size, angle, OUTER_R)} to={point(size, SEMI_ANGLES[i], SEMI_R)} active={advanced(tie, own)} />
        );
      }))}
      {SEMI_ANGLES.map((angle, i) => (
        <Line key={`s${i}`} from={point(size, angle, SEMI_R)} to={point(size, FINAL_ANGLES[Math.floor(i / 2)], FINAL_R)} active={advanced(rounds.semis[Math.floor(i / 2)], semiTeams[i])} />
      ))}
      {FINAL_ANGLES.map((angle, i) => (
        <Line key={`f${i}`} from={point(size, angle, FINAL_R)} to={center} active={advanced(rounds.final, finalists[i])} />
      ))}

      {OUTER_ANGLES.map((angles, i) => {
        const tie = rounds.cuartos[i];
        // El que avanzó va primero para que su línea coincida con el semifinalista.
        const ordered = tie ? [...tie.teams].sort((a, b) => Number(b.id === semiTeams[i]?.id) - Number(a.id === semiTeams[i]?.id)) : [null, null];
        return angles.map((angle, j) => (
          <Node key={`on${i}${j}`} at={point(size, angle, OUTER_R)} size={outerSize} team={ordered[j]} winner={advanced(tie, ordered[j])} out={isOut(tie, ordered[j])} />
        ));
      })}
      {SEMI_ANGLES.map((angle, i) => {
        const tie = rounds.semis[Math.floor(i / 2)];
        return <Node key={`sn${i}`} at={point(size, angle, SEMI_R)} size={semiSize} team={semiTeams[i]} winner={advanced(tie, semiTeams[i])} out={isOut(tie, semiTeams[i])} />;
      })}
      {FINAL_ANGLES.map((angle, i) => (
        <Node key={`fn${i}`} at={point(size, angle, FINAL_R)} size={finalSize} team={finalists[i]} winner={advanced(rounds.final, finalists[i])} out={isOut(rounds.final, finalists[i])} />
      ))}

      {rounds.champion ? (
        <Node at={center} size={size * 0.15} team={rounds.champion} winner />
      ) : (
        <Text style={[s.trophy, { left: center.x - 20, top: center.y - 18 }]}>🏆</Text>
      )}
    </View>
  );
}

// Las horas llegan en UTC sin zona; la Ciudad de México es UTC-6.
function legDate(value: string | null): string {
  if (!value) return '';
  const d = new Date(new Date(`${value}Z`).getTime() - 6 * 3600 * 1000);
  const two = (n: number) => String(n).padStart(2, '0');
  return `${two(d.getUTCDate())}/${two(d.getUTCMonth() + 1)} ${two(d.getUTCHours())}:${two(d.getUTCMinutes())}`;
}

const DECIDED: Record<string, string> = {
  posicion: 'Avanza por mejor posición en la tabla',
  manual: 'Definido en penales',
};

function TieCard({ tie }: { tie: BracketTie }) {
  const scoreFor = (leg: BracketLeg | undefined, id: string) => {
    if (!leg || leg.status === 'scheduled') return '–';
    const score = leg.home_id === id ? leg.home_score : leg.away_score;
    return score === null ? '–' : String(score);
  };
  const ida = tie.legs.find(l => l.leg === 'ida');
  const vuelta = tie.legs.find(l => l.leg === 'vuelta');
  const pending = tie.legs.filter(l => l.status === 'scheduled' && l.start_at);
  const live = tie.legs.some(l => l.status === 'live');

  return (
    <View style={s.card}>
      <View style={s.row}>
        <Text style={[s.teamCol, s.head]}>{live ? '● EN VIVO' : ''}</Text>
        <Text style={[s.num, s.head]}>IDA</Text>
        <Text style={[s.num, s.head]}>VTA</Text>
        <Text style={[s.num, s.head]}>GLOBAL</Text>
      </View>
      {tie.teams.map((team, i) => (
        <View key={team.id} style={[s.row, isOut(tie, team) && s.rowOut]}>
          <View style={[s.teamCol, s.teamCell]}>
            <TeamShield shortName={team.short_name} shieldUrl={team.shield_url} style={s.shield} />
            <Text style={[s.team, advanced(tie, team) && s.teamWinner]} numberOfLines={1}>{team.name}</Text>
          </View>
          <Text style={s.num}>{scoreFor(ida, team.id)}</Text>
          <Text style={s.num}>{scoreFor(vuelta, team.id)}</Text>
          <Text style={[s.num, s.global]}>{tie.aggregate ? tie.aggregate[i] : '–'}</Text>
        </View>
      ))}
      {pending.map(leg => (
        <Text key={leg.start_at} style={s.note}>
          {leg.leg === 'vuelta' ? 'Vuelta' : 'Ida'}: {legDate(leg.start_at)} h (centro de México)
        </Text>
      ))}
      {tie.decided_by && DECIDED[tie.decided_by] ? <Text style={s.note}>{DECIDED[tie.decided_by]}</Text> : null}
    </View>
  );
}

export default function CircularBracket({ rounds }: { rounds: BracketRounds }) {
  const { width } = useWindowDimensions();
  const size = Math.min(width - 24, 460);
  const sections = [
    { title: 'FINAL', ties: [rounds.final] },
    { title: 'SEMIFINALES', ties: rounds.semis },
    { title: 'CUARTOS DE FINAL', ties: rounds.cuartos },
  ];

  return (
    <ScrollView contentContainerStyle={s.content}>
      <Wheel rounds={rounds} size={size} />
      {rounds.champion && <Text style={s.champion}>CAMPEÓN: {rounds.champion.name.toUpperCase()}</Text>}
      {sections.map(section => {
        const ties = section.ties.filter((t): t is BracketTie => !!t);
        if (ties.length === 0) return null;
        return (
          <View key={section.title} style={s.section}>
            <Text style={s.sectionTitle}>{section.title}</Text>
            {ties.map(tie => <TieCard key={tie.teams.map(t => t.id).join('-')} tie={tie} />)}
          </View>
        );
      })}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  content: { paddingVertical: 12, paddingHorizontal: 12, alignItems: 'stretch' },
  node: { position: 'absolute', alignItems: 'center', justifyContent: 'center', backgroundColor: '#151515', borderWidth: 2, borderColor: LINE },
  nodeWinner: { borderColor: RED },
  nodeOut: { opacity: 0.35 },
  unknown: { color: '#666', fontSize: 16, fontWeight: '700' },
  trophy: { position: 'absolute', width: 40, textAlign: 'center', fontSize: 28 },
  champion: { color: '#FFF', fontWeight: '800', textAlign: 'center', marginTop: 8, fontSize: 16 },
  section: { marginTop: 18, width: '100%', maxWidth: 460, alignSelf: 'center' },
  sectionTitle: { color: RED, fontWeight: '800', fontSize: 12, letterSpacing: 1, marginBottom: 8 },
  card: { backgroundColor: '#121212', borderRadius: 10, borderWidth: 1, borderColor: LINE, padding: 10, marginBottom: 8 },
  row: { flexDirection: 'row', alignItems: 'center', paddingVertical: 3 },
  rowOut: { opacity: 0.45 },
  head: { color: '#777', fontSize: 10, fontWeight: '700' },
  teamCol: { flex: 1 },
  teamCell: { flexDirection: 'row', alignItems: 'center' },
  shield: { width: 22, height: 22, marginRight: 8 },
  team: { color: '#DDD', fontSize: 13, flexShrink: 1 },
  teamWinner: { color: '#FFF', fontWeight: '800' },
  num: { width: 48, textAlign: 'center', color: '#DDD', fontSize: 13 },
  global: { color: '#FFF', fontWeight: '800' },
  note: { color: '#999', fontSize: 11, marginTop: 6 },
});
