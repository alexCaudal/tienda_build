import { q } from '../lib/db.mjs';
import { dispatch } from '../lib/flametree.mjs';

export const config = { schedule: '* * * * *' };

export default async () => {
  try {
    const status = await dispatch(q);
    if (!['idle','disabled'].includes(status)) console.log('ft_vexi', status);
  } catch {
    // Never log DB errors or response bodies, which may contain contact data.
    throw new Error('ft_vexi: check database and pending reservations');
  }
};
