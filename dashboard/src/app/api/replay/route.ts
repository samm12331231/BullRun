import cases from "@/data/replay-results.json";
import { readFile } from "node:fs/promises";
export const dynamic = "force-static";
export async function GET() {
  const session = JSON.parse(
    await readFile("public/replay_session.json", "utf8"),
  );
  return Response.json({ ...session, examples: cases.examples });
}
