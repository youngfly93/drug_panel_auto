<template>
  <svg aria-hidden="true" viewBox="0 0 760 340" fill="none" class="helix-art">
    <g stroke="currentColor" stroke-width="1" opacity=".34">
      <path v-for="i in 77" :key="i" :d="'M'+(i-1)*10+' 305v'+(i%5===1?12:5)" />
      <path d="M98 38h14m-7-7v14m484 216h14m-7-7v14M300 226h14m-7-7v14"/>
    </g>
    <g transform="rotate(-12 380 170)">
      <g v-for="(pair,i) in pairs" :key="i">
        <line :x1="pair.a.x" :y1="pair.a.y" :x2="pair.b.x" :y2="pair.b.y"
          stroke="currentColor" :stroke-width="i%4===0 ? 2 : 1.1" :opacity="i%4===0 ? .56 : .27"/>
        <circle :cx="pair.a.x" :cy="pair.a.y" :r="pair.a.size" fill="var(--strand-a)" />
        <circle :cx="pair.b.x" :cy="pair.b.y" :r="pair.b.size" fill="var(--strand-b)" />
      </g>
      <g v-for="strand in strands" :key="strand.path" :opacity="strand.opacity">
        <path :d="strand.path" :stroke="strand.color" :stroke-width="strand.width" />
      </g>
    </g>
  </svg>
</template>

<script setup lang="ts">
// Offset the two backbones in depth so their bases cross in perspective.
function point(i: number, phase: number) {
  const angle = i * Math.PI / 34 + phase
  const depth = Math.cos(angle)
  return {
    x: Math.round(i * 7 + 18 * depth - 70),
    y: Math.round(170 + 93 * Math.sin(angle)),
    size: 2.8 + depth * 1.45,
  }
}
const samples = Array.from({ length: 131 }, (_, i) => i)
const pairs = samples.map(i => ({ a: point(i, 0), b: point(i, Math.PI) }))
const strands = [0, Math.PI].flatMap(phase => [-3, -2, -1, 0, 1, 2, 3].map(offset => ({
  color: phase ? 'var(--strand-b)' : 'var(--strand-a)',
  width: offset ? 1.15 : 2.4,
  opacity: 1 - Math.abs(offset) * .24,
  path: 'M' + samples.map(i => {
    const { x, y } = point(i, phase + offset * .072)
    return x + ',' + y
  }).join(' L'),
})))
</script>
