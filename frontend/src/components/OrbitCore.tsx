import { useMemo, useRef } from 'react'
import { Canvas, useFrame } from '@react-three/fiber'
import * as THREE from 'three'

export type OrbitVisualState =
  | 'idle'
  | 'standby'
  | 'wake_detected'
  | 'acknowledging'
  | 'paused'
  | 'disconnected'
  | 'listening'
  | 'understanding'
  | 'thinking'
  | 'processing'
  | 'observing'
  | 'planning'
  | 'executing'
  | 'verifying'
  | 'responding'
  | 'interrupted'
  | 'awaiting_approval'
  | 'success'
  | 'error'

type StatePalette = {
  core: string
  ringA: string
  ringB: string
  ringC: string
  particle: string
  speed: number
  pulse: number
  nodeOpacity: number
  glowScale: number
}

const PALETTES: Record<OrbitVisualState, StatePalette> = {
  idle: { core: '#3b82f6', ringA: '#38bdf8', ringB: '#7c3aed', ringC: '#60a5fa', particle: '#93c5fd', speed: 0.25, pulse: 0.04, nodeOpacity: 0.22, glowScale: 1.0 },
  standby: { core: '#3b82f6', ringA: '#38bdf8', ringB: '#6366f1', ringC: '#60a5fa', particle: '#93c5fd', speed: 0.22, pulse: 0.04, nodeOpacity: 0.2, glowScale: 1.0 },
  wake_detected: { core: '#38bdf8', ringA: '#67e8f9', ringB: '#c084fc', ringC: '#e0f2fe', particle: '#ffffff', speed: 1.65, pulse: 0.19, nodeOpacity: 0.9, glowScale: 1.28 },
  acknowledging: { core: '#22d3ee', ringA: '#67e8f9', ringB: '#a78bfa', ringC: '#bae6fd', particle: '#e0f2fe', speed: 1.1, pulse: 0.14, nodeOpacity: 0.72, glowScale: 1.2 },
  paused: { core: '#334155', ringA: '#475569', ringB: '#6366f1', ringC: '#38bdf8', particle: '#64748b', speed: 0.1, pulse: 0.02, nodeOpacity: 0.12, glowScale: 0.92 },
  disconnected: { core: '#475569', ringA: '#94a3b8', ringB: '#334155', ringC: '#64748b', particle: '#64748b', speed: 0.05, pulse: 0.015, nodeOpacity: 0.08, glowScale: 0.86 },
  listening: { core: '#06b6d4', ringA: '#22d3ee', ringB: '#38bdf8', ringC: '#a78bfa', particle: '#67e8f9', speed: 0.8, pulse: 0.13, nodeOpacity: 0.5, glowScale: 1.16 },
  understanding: { core: '#a855f7', ringA: '#38bdf8', ringB: '#c084fc', ringC: '#22d3ee', particle: '#e9d5ff', speed: 1.15, pulse: 0.1, nodeOpacity: 0.7, glowScale: 1.14 },
  thinking: { core: '#22d3ee', ringA: '#38bdf8', ringB: '#a855f7', ringC: '#818cf8', particle: '#bae6fd', speed: 1.35, pulse: 0.09, nodeOpacity: 0.65, glowScale: 1.12 },
  processing: { core: '#06b6d4', ringA: '#38bdf8', ringB: '#8b5cf6', ringC: '#67e8f9', particle: '#cffafe', speed: 1.45, pulse: 0.1, nodeOpacity: 0.78, glowScale: 1.16 },
  observing: { core: '#0ea5e9', ringA: '#38bdf8', ringB: '#6366f1', ringC: '#22d3ee', particle: '#7dd3fc', speed: 0.9, pulse: 0.07, nodeOpacity: 0.45, glowScale: 1.08 },
  planning: { core: '#6366f1', ringA: '#22d3ee', ringB: '#c084fc', ringC: '#60a5fa', particle: '#c4b5fd', speed: 0.95, pulse: 0.08, nodeOpacity: 0.95, glowScale: 1.14 },
  executing: { core: '#06b6d4', ringA: '#60a5fa', ringB: '#22d3ee', ringC: '#a78bfa', particle: '#a5f3fc', speed: 1.85, pulse: 0.13, nodeOpacity: 0.72, glowScale: 1.2 },
  verifying: { core: '#14b8a6', ringA: '#2dd4bf', ringB: '#38bdf8', ringC: '#99f6e4', particle: '#99f6e4', speed: 1.05, pulse: 0.08, nodeOpacity: 0.68, glowScale: 1.13 },
  responding: { core: '#10b981', ringA: '#34d399', ringB: '#22d3ee', ringC: '#6ee7b7', particle: '#a7f3d0', speed: 0.9, pulse: 0.11, nodeOpacity: 0.62, glowScale: 1.16 },
  interrupted: { core: '#f97316', ringA: '#fb923c', ringB: '#ef4444', ringC: '#fdba74', particle: '#fed7aa', speed: 0.6, pulse: 0.14, nodeOpacity: 0.42, glowScale: 1.08 },
  awaiting_approval: { core: '#f59e0b', ringA: '#fbbf24', ringB: '#f97316', ringC: '#fde68a', particle: '#fcd34d', speed: 0.45, pulse: 0.08, nodeOpacity: 0.52, glowScale: 1.12 },
  success: { core: '#10b981', ringA: '#34d399', ringB: '#6ee7b7', ringC: '#22d3ee', particle: '#6ee7b7', speed: 0.75, pulse: 0.1, nodeOpacity: 0.6, glowScale: 1.18 },
  error: { core: '#ef4444', ringA: '#f87171', ringB: '#dc2626', ringC: '#fca5a5', particle: '#fca5a5', speed: 0.35, pulse: 0.07, nodeOpacity: 0.32, glowScale: 1.05 },
}

function OrbitScene({ state, micLevel, reducedMotion }: { state: OrbitVisualState; micLevel: number; reducedMotion: boolean }) {
  const groupRef = useRef<THREE.Group>(null)
  const coreRef = useRef<THREE.Mesh>(null)
  const shellRef = useRef<THREE.Mesh>(null)
  const glowRef = useRef<THREE.Mesh>(null)
  const ringARef = useRef<THREE.Mesh>(null)
  const ringBRef = useRef<THREE.Mesh>(null)
  const ringCRef = useRef<THREE.Mesh>(null)
  const particlesRef = useRef<THREE.Points>(null)
  const nodesGroupRef = useRef<THREE.Group>(null)

  const targetPalette = PALETTES[state] || PALETTES.idle
  const coreColor = useRef(new THREE.Color(targetPalette.core))
  const ringAColor = useRef(new THREE.Color(targetPalette.ringA))
  const ringBColor = useRef(new THREE.Color(targetPalette.ringB))
  const ringCColor = useRef(new THREE.Color(targetPalette.ringC))
  const particleColor = useRef(new THREE.Color(targetPalette.particle))

  const { particlePositions, nodePositions, connectionPositions } = useMemo(() => {
    const count = 160
    const pPos = new Float32Array(count * 3)
    for (let i = 0; i < count; i++) {
      const r = 1.65 + (i % 7) * 0.21 + ((i * 13) % 11) * 0.03
      const theta = i * 2.39996
      const phi = Math.acos(1 - (2 * (i + 0.5)) / count)
      pPos[i * 3] = r * Math.sin(phi) * Math.cos(theta)
      pPos[i * 3 + 1] = r * Math.cos(phi)
      pPos[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta)
    }

    const nCount = 12
    const nodes: [number, number, number][] = []
    for (let i = 0; i < nCount; i++) {
      const r = 1.72
      const theta = i * 2.39996
      const phi = Math.acos(1 - (2 * (i + 0.5)) / nCount)
      nodes.push([
        r * Math.sin(phi) * Math.cos(theta),
        r * Math.cos(phi),
        r * Math.sin(phi) * Math.sin(theta),
      ])
    }

    const lines: number[] = []
    for (let i = 0; i < nCount; i++) {
      for (let j = i + 1; j < nCount; j++) {
        const dx = nodes[i][0] - nodes[j][0]
        const dy = nodes[i][1] - nodes[j][1]
        const dz = nodes[i][2] - nodes[j][2]
        if (Math.sqrt(dx * dx + dy * dy + dz * dz) < 2.15) {
          lines.push(...nodes[i], ...nodes[j])
        }
      }
    }

    return {
      particlePositions: pPos,
      nodePositions: nodes,
      connectionPositions: new Float32Array(lines),
    }
  }, [])

  const particleGeo = useMemo(() => {
    const geo = new THREE.BufferGeometry()
    geo.setAttribute('position', new THREE.BufferAttribute(particlePositions, 3))
    return geo
  }, [particlePositions])

  const lineGeo = useMemo(() => {
    const geo = new THREE.BufferGeometry()
    geo.setAttribute('position', new THREE.BufferAttribute(connectionPositions, 3))
    return geo
  }, [connectionPositions])

  useFrame(({ clock }, rawDelta) => {
    const dt = Math.min(rawDelta, 0.05)
    const t = clock.getElapsedTime()
    const pal = PALETTES[state] || PALETTES.idle
    const motion = reducedMotion ? 0.05 : 1.0
    const audioBoost = state === 'listening' ? Math.min(0.45, micLevel * 8.0) : 0

    // Smooth color transitions between real agent states.
    const lerpSpeed = Math.min(1, dt * 4.5)
    coreColor.current.lerp(new THREE.Color(pal.core), lerpSpeed)
    ringAColor.current.lerp(new THREE.Color(pal.ringA), lerpSpeed)
    ringBColor.current.lerp(new THREE.Color(pal.ringB), lerpSpeed)
    ringCColor.current.lerp(new THREE.Color(pal.ringC), lerpSpeed)
    particleColor.current.lerp(new THREE.Color(pal.particle), lerpSpeed)

    const breath = 1 + Math.sin(t * (1.6 + pal.speed * 1.4)) * pal.pulse * motion + audioBoost

    if (coreRef.current) {
      coreRef.current.scale.setScalar(breath)
      const mat = coreRef.current.material as THREE.MeshPhysicalMaterial
      mat.color.copy(coreColor.current)
      mat.emissive.copy(coreColor.current)
      mat.emissiveIntensity = 0.72 + audioBoost * 1.6 + (state === 'thinking' || state === 'executing' ? 0.35 : 0)
    }

    if (glowRef.current) {
      glowRef.current.scale.setScalar(pal.glowScale * (1.0 + audioBoost * 0.65) * (1 + Math.sin(t * 2) * 0.03 * motion))
      const mat = glowRef.current.material as THREE.MeshBasicMaterial
      mat.color.copy(coreColor.current)
    }

    if (shellRef.current) {
      shellRef.current.rotation.y += dt * 0.28 * pal.speed * motion
      shellRef.current.rotation.x += dt * 0.14 * pal.speed * motion
      shellRef.current.scale.setScalar(1.0 + audioBoost * 0.4)
      const mat = shellRef.current.material as THREE.MeshBasicMaterial
      mat.color.copy(ringAColor.current)
    }

    if (ringARef.current) {
      ringARef.current.rotation.z += dt * 0.55 * pal.speed * motion
      ringARef.current.scale.setScalar(1.0 + audioBoost * 0.35)
      ;(ringARef.current.material as THREE.MeshBasicMaterial).color.copy(ringAColor.current)
    }
    if (ringBRef.current) {
      ringBRef.current.rotation.x -= dt * 0.42 * pal.speed * motion
      ringBRef.current.rotation.y += dt * 0.3 * pal.speed * motion
      ringBRef.current.scale.setScalar(1.0 + audioBoost * 0.22)
      ;(ringBRef.current.material as THREE.MeshBasicMaterial).color.copy(ringBColor.current)
    }
    if (ringCRef.current) {
      ringCRef.current.rotation.y -= dt * 0.62 * pal.speed * motion
      ringCRef.current.scale.setScalar(1.0 + audioBoost * 0.5)
      ;(ringCRef.current.material as THREE.MeshBasicMaterial).color.copy(ringCColor.current)
    }
    if (particlesRef.current) {
      particlesRef.current.rotation.y += dt * 0.12 * pal.speed * motion
      particlesRef.current.rotation.x = Math.sin(t * 0.2) * 0.12 * motion
      ;(particlesRef.current.material as THREE.PointsMaterial).color.copy(particleColor.current)
    }
    if (nodesGroupRef.current) {
      nodesGroupRef.current.rotation.y -= dt * 0.2 * pal.speed * motion
      nodesGroupRef.current.rotation.z += dt * 0.08 * pal.speed * motion
    }
    if (groupRef.current) {
      groupRef.current.position.y = Math.sin(t * 1.1) * 0.06 * motion
    }
  })

  return (
    <group ref={groupRef}>
      {/* Soft inner core */}
      <mesh ref={coreRef}>
        <sphereGeometry args={[0.78, 36, 36]} />
        <meshPhysicalMaterial
          color={targetPalette.core}
          emissive={targetPalette.core}
          emissiveIntensity={0.85}
          roughness={0.18}
          metalness={0.4}
          transparent
          opacity={0.9}
        />
      </mesh>

      {/* Atmospheric halo */}
      <mesh ref={glowRef}>
        <sphereGeometry args={[1.08, 28, 28]} />
        <meshBasicMaterial color={targetPalette.core} transparent opacity={0.12} side={THREE.BackSide} blending={THREE.AdditiveBlending} depthWrite={false} />
      </mesh>

      {/* Geodesic neural shell */}
      <mesh ref={shellRef}>
        <icosahedronGeometry args={[1.08, 1]} />
        <meshBasicMaterial color={targetPalette.ringA} wireframe transparent opacity={0.28} />
      </mesh>

      {/* Three rotating gyroscopic orbital rings */}
      <mesh ref={ringARef} rotation={[Math.PI / 2.2, 0.25, 0]}>
        <torusGeometry args={[1.42, 0.016, 12, 96]} />
        <meshBasicMaterial color={targetPalette.ringA} transparent opacity={0.78} />
      </mesh>
      <mesh ref={ringBRef} rotation={[Math.PI / 3.1, -0.8, 0.4]}>
        <torusGeometry args={[1.66, 0.012, 12, 96]} />
        <meshBasicMaterial color={targetPalette.ringB} transparent opacity={0.62} />
      </mesh>
      <mesh ref={ringCRef} rotation={[-Math.PI / 2.6, 0.65, -0.3]}>
        <torusGeometry args={[1.92, 0.009, 10, 96]} />
        <meshBasicMaterial color={targetPalette.ringC} transparent opacity={0.44} />
      </mesh>

      {/* Connected neural planning constellation */}
      <group ref={nodesGroupRef}>
        <lineSegments geometry={lineGeo}>
          <lineBasicMaterial color={targetPalette.ringA} transparent opacity={targetPalette.nodeOpacity * 0.45} />
        </lineSegments>
        {nodePositions.map((pos, idx) => (
          <mesh key={idx} position={pos}>
            <sphereGeometry args={[0.045, 10, 10]} />
            <meshBasicMaterial color={idx % 2 === 0 ? targetPalette.ringA : targetPalette.ringB} transparent opacity={targetPalette.nodeOpacity} />
          </mesh>
        ))}
      </group>

      {/* Lightweight GPU particle field */}
      <points ref={particlesRef} geometry={particleGeo}>
        <pointsMaterial color={targetPalette.particle} size={0.032} transparent opacity={0.72} depthWrite={false} />
      </points>
    </group>
  )
}

export default function OrbitCoreCanvas({ state, micLevel, reducedMotion }: { state: OrbitVisualState; micLevel: number; reducedMotion: boolean }) {
  return (
    <Canvas
      dpr={[1, 1.5]}
      camera={{ position: [0, 0, 5.2], fov: 42 }}
      gl={{ antialias: true, alpha: true, powerPreference: 'low-power' }}
      style={{ width: '100%', height: '100%' }}
    >
      <ambientLight intensity={0.45} />
      <pointLight position={[4, 4, 5]} intensity={1.8} color="#7dd3fc" />
      <pointLight position={[-4, -3, -2]} intensity={1.1} color="#a78bfa" />
      <OrbitScene state={state} micLevel={micLevel} reducedMotion={reducedMotion} />
    </Canvas>
  )
}
