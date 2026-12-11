import { PgAggregatesPreset } from "@graphile/pg-aggregates";
import { makePgService } from "postgraphile/adaptors/pg";
import { PostGraphileAmberPreset } from "postgraphile/presets/amber";
import { makePgSmartTagsFromFilePlugin } from "postgraphile/utils";

export default {
  extends: [PostGraphileAmberPreset, PgAggregatesPreset],
  plugins: [makePgSmartTagsFromFilePlugin("./postgraphile.tags.json5")],
  pgServices: [makePgService({ connectionString: process.env.DATABASE_URL, schemas: ["public"] })],
  grafserv: { port: Number(process.env.PORT) },
  grafast: {
    context(requestContext) {
      const role = requestContext.node?.req.headers["x-role"];
      return role === "card_analyst" ? { pgSettings: { role } } : {};
    },
  },
};
