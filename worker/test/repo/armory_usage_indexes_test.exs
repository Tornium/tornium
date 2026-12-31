# Copyright (C) 2021-2025 tiksan
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

defmodule Tornium.Test.Repo.ArmoryUsageIndexes do
  use Tornium.RepoCase, async: true

  @indexes %{
    "armory_usage_faction_id_timestamp_index" => "faction_id, timestamp",
    "armory_usage_faction_id_action_timestamp_index" => "faction_id, action, timestamp",
    "armory_usage_faction_id_user_id_timestamp_index" => "faction_id, user_id, timestamp",
    "armory_usage_faction_id_item_id_timestamp_index" => "faction_id, item_id, timestamp"
  }

  test "armory_usage is indexed for the log filters" do
    %{rows: rows} =
      Tornium.Repo.query!("""
      SELECT i.relname, string_agg(a.attname, ', ' ORDER BY k.ord)
      FROM pg_index x
      JOIN pg_class i ON i.oid = x.indexrelid
      JOIN pg_class t ON t.oid = x.indrelid
      JOIN LATERAL unnest(x.indkey) WITH ORDINALITY AS k(attnum, ord) ON true
      JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
      WHERE t.relname = 'armory_usage' AND t.relnamespace = current_schema()::regnamespace
      GROUP BY i.relname
      """)

    indexes = Map.new(rows, fn [name, columns] -> {name, columns} end)

    assert Map.take(indexes, Map.keys(@indexes)) == @indexes
  end
end
