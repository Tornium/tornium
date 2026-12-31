defmodule Tornium.Repo.Migrations.AddArmoryUsageIndexes do
  use Ecto.Migration

  def change do
    create_if_not_exists(index(:armory_usage, [:faction_id, :timestamp]))
    create_if_not_exists(index(:armory_usage, [:faction_id, :action, :timestamp]))
    create_if_not_exists(index(:armory_usage, [:faction_id, :user_id, :timestamp]))
    create_if_not_exists(index(:armory_usage, [:faction_id, :item_id, :timestamp]))
  end
end
