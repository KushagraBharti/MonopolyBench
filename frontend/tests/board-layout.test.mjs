import assert from 'node:assert/strict'
import { test } from 'node:test'
import { getGridPosition, getCSSPosition, getBoardSide, getTokenPlacement, getTokenZone, CORNER_PERCENT } from '../src/components/board/utils.ts'

test('all 40 token positions line up with distinct perimeter cells and the four wider corners', () => {
  const positions = Array.from({ length: 40 }, (_, i) => getGridPosition(i))
  assert.equal(new Set(positions.map(p => `${p.row},${p.col}`)).size, 40)
  assert.deepEqual([0, 10, 20, 30].map(getGridPosition), [{ row: 11, col: 11 }, { row: 11, col: 1 }, { row: 1, col: 1 }, { row: 1, col: 11 }])
  for (const [index, { row, col }] of positions.entries()) {
    assert.ok(row === 1 || row === 11 || col === 1 || col === 11)
    const p = getCSSPosition(index)
    assert.ok(p.x > 0 && p.x < 100 && p.y > 0 && p.y < 100)
    if (row === 1) assert.equal(p.y, CORNER_PERCENT / 2)
    if (col === 1) assert.equal(p.x, CORNER_PERCENT / 2)
  }
  assert.ok(getCSSPosition(1).x < getCSSPosition(0).x)
  assert.deepEqual([1, 11, 21, 31].map(getBoardSide), ['bottom', 'left', 'top', 'right'])
})

test('up to four active tokens fit GO and jail, with visitors outside the cell', () => {
  for (const position of [0, 10]) for (const inJail of [false, true]) {
    for (let count = 1; count <= 4; count++) for (let index = 0; index < count; index++) {
      const p = getTokenPlacement(position, inJail, count, index)
      const visiting = position === 10 && !inJail
      const radius = ((visiting ? 3 : 3.6) / 2 + 0.6 + 0.5) * 1.1
      const x = p.x + p.dx, y = p.y + p.dy
      assert.ok(x - radius >= 0 && x + radius <= 100, `horizontal clipping: ${position}/${inJail}/${count}/${index}`)
      assert.ok(y - radius >= 0 && y + radius <= 100, `vertical clipping: ${position}/${inJail}/${count}/${index}`)
      if (position === 10) {
        assert.ok(x < CORNER_PERCENT && y > 100 - CORNER_PERCENT)
        assert.equal(x > CORNER_PERCENT * 0.3 && y < 100 - CORNER_PERCENT * 0.3, inJail)
      }
    }
  }
  assert.notEqual(getTokenZone(10, true), getTokenZone(10, false))
  assert.equal(getTokenZone(0, true), getTokenZone(0, false))
})
