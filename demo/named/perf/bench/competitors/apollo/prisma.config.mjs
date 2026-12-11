// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// The Prisma CLI's config (Prisma 7 reads the database URL here, not from the schema): `prisma db
// pull` introspects the bench PostgreSQL database into schema.prisma at container start.
import { defineConfig } from "prisma/config";

const url = process.env.DATABASE_URL;
if (!url) {
  throw new Error("DATABASE_URL is not set: Prisma has no database to introspect");
}

export default defineConfig({ schema: "schema.prisma", datasource: { url } });
