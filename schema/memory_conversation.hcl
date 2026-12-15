table "memory_conversation" {
  schema = schema.public
  column "id" {
    null = false
    type = bigint
    identity {
      generated = ALWAYS
    }
  }
  column "feature" {
    null = false
    type = text
  }
  column "user_id" {
    null = false
    type = bigint
  }
  column "channel_id" {
    null = true
    type = bigint
  }
  column "message_url" {
    null    = false
    type    = text
    default = ""
  }
  column "thread_url" {
    null    = false
    type    = text
    default = ""
  }
  column "question" {
    null = false
    type = text
  }
  column "answer" {
    null    = false
    type    = text
    default = ""
  }
  column "created_at" {
    null    = false
    type    = timestamptz
    default = sql("now()")
  }
  column "search" {
    null = true
    type = tsvector
    as {
      expr = "to_tsvector('simple'::regconfig, question || ' ' || answer)"
      type = STORED
    }
  }
  primary_key {
    columns = [column.id]
  }
  index "memory_conversation_search" {
    type    = GIN
    columns = [column.search]
  }
  index "memory_conversation_user_id_created_at" {
    columns = [column.user_id, column.created_at]
  }
  index "memory_conversation_created_at" {
    columns = [column.created_at]
  }
}
