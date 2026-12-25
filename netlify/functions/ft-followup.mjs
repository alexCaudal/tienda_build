import { dispatch } from "../lib/flametree.mjs";

export default async () => {
  const results = await dispatch();
  if (results.length) console.log("ft_followup", results);
  return new Response(null, { status: 204 });
};
export const config = { schedule: "* * * * *" };
