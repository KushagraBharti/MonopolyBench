export interface CardDefinition {
  title: string
  description: string
}

const cards: Record<string, CardDefinition> = {
  ADVANCE_TO_GO: { title: 'Advance to Go', description: 'Advance to Go. Collect $200.' },
  GO_TO_ILLINOIS_AVE: { title: 'Go to Illinois Avenue', description: 'Advance to Illinois Avenue. If you pass Go, collect $200.' },
  GO_TO_ST_CHARLES_PLACE: { title: 'Go to St. Charles Place', description: 'Advance to St. Charles Place. If you pass Go, collect $200.' },
  GO_TO_NEAREST_UTILITY: { title: 'Go to Nearest Utility', description: 'Advance to the nearest Utility. If unowned, you may buy it; if owned, pay rent.' },
  GO_TO_NEAREST_RAILROAD: { title: 'Go to Nearest Railroad', description: 'Advance to the nearest Railroad. If unowned, you may buy it; if owned, pay rent.' },
  BANK_PAYS_YOU_DIVIDEND_50: { title: 'Bank Pays You $50', description: 'Bank pays you $50.' },
  GET_OUT_OF_JAIL_FREE: { title: 'Get Out of Jail Free', description: 'Get Out of Jail Free. Keep until needed or trade.' },
  GO_BACK_3_SPACES: { title: 'Go Back 3 Spaces', description: 'Go back 3 spaces.' },
  GO_TO_JAIL: { title: 'Go to Jail', description: 'Go directly to Jail. Do not pass Go; do not collect $200.' },
  GENERAL_REPAIRS: { title: 'General Repairs', description: 'Pay $25 per house and $100 per hotel.' },
  PAY_POOR_TAX_15: { title: 'Pay Poor Tax $15', description: 'Pay poor tax of $15.' },
  TAKE_TRIP_TO_READING_RR: { title: 'Take a Trip to Reading Railroad', description: 'Take a trip to Reading Railroad. If you pass Go, collect $200.' },
  ADVANCE_TO_BOARDWALK: { title: 'Advance to Boardwalk', description: 'Advance to Boardwalk.' },
  ELECTED_CHAIRMAN_PAY_EACH_PLAYER_50: { title: 'Elected Chairman (Pay $50 Each)', description: 'Pay each player $50.' },
  BUILDING_LOAN_MATURES_RECEIVE_150: { title: 'Building Loan Matures (Collect $150)', description: 'Collect $150.' },
  BANK_ERROR_COLLECT_200: { title: 'Bank Error in Your Favor (Collect $200)', description: 'Collect $200.' },
  DOCTOR_FEE_PAY_50: { title: "Doctor's Fee (Pay $50)", description: 'Pay $50.' },
  SALE_OF_STOCK_COLLECT_50: { title: 'Sale of Stock (Collect $50)', description: 'Collect $50.' },
  HOLIDAY_FUND_RECEIVE_100: { title: 'Holiday Fund Matures (Collect $100)', description: 'Collect $100.' },
  INCOME_TAX_REFUND_COLLECT_20: { title: 'Income Tax Refund (Collect $20)', description: 'Collect $20.' },
  BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER: { title: 'Birthday (Collect $10 Each)', description: 'Collect $10 from each player.' },
  LIFE_INSURANCE_COLLECT_100: { title: 'Life Insurance (Collect $100)', description: 'Collect $100.' },
  HOSPITAL_FEES_PAY_100: { title: 'Hospital Fees (Pay $100)', description: 'Pay $100.' },
  SCHOOL_FEES_PAY_50: { title: 'School Fees (Pay $50)', description: 'Pay $50.' },
  CONSULTANCY_FEE_COLLECT_25: { title: 'Consultancy Fee (Collect $25)', description: 'Collect $25.' },
  STREET_REPAIRS: { title: 'Street Repairs', description: 'Pay $40 per house and $115 per hotel.' },
  BEAUTY_CONTEST_COLLECT_10: { title: 'Beauty Contest (Collect $10)', description: 'Collect $10.' },
  INHERIT_100: { title: 'Inherit $100', description: 'Collect $100.' },
}

const normalize = (id: string) =>
  id.trim().replace(/[^A-Za-z0-9]+/g, '_').toUpperCase().replace(/^GO_TO_NEAREST_RAILROAD_[AB]$/, 'GO_TO_NEAREST_RAILROAD')

export function formatCardTitle(id: string) {
  return cards[normalize(id)]?.title ?? id.replace(/_/g, ' ')
}

export function getCardDetails(deck: 'CHANCE' | 'COMMUNITY_CHEST', id: string): CardDefinition {
  const known = cards[normalize(id)]
  if (known) return known
  const title = formatCardTitle(id)
  return { title, description: `${deck === 'CHANCE' ? 'Chance' : 'Community Chest'} card: ${title}.` }
}
