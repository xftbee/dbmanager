-- Golden Set NL2SQL 评测用固定 schema（小电商 + 门店），刻意与业务库解耦：
-- 版本固定、含外键关系、字段命名贴近真实，便于人工判定「生成的 SQL 对不对」。
CREATE TABLE stores (
    id          INT PRIMARY KEY,
    name        VARCHAR(64)  NOT NULL,      -- 门店名称
    region      VARCHAR(32)  NOT NULL,      -- 大区：华东/华南/华北
    opened_at   DATE         NOT NULL,      -- 开店日期
    status      VARCHAR(16)  NOT NULL       -- open / closed
);

CREATE TABLE customers (
    id          INT PRIMARY KEY,
    store_id    INT          NOT NULL,      -- 归属门店
    name        VARCHAR(64)  NOT NULL,
    phone       VARCHAR(20)  NOT NULL,
    level       VARCHAR(16)  NOT NULL,      -- normal / silver / gold
    created_at  DATETIME     NOT NULL,
    FOREIGN KEY (store_id) REFERENCES stores(id)
);

CREATE TABLE products (
    id          INT PRIMARY KEY,
    name        VARCHAR(64)   NOT NULL,
    category    VARCHAR(32)   NOT NULL,     -- 洗发护发 / 染烫产品 / 造型用品
    price       DECIMAL(10,2) NOT NULL,     -- 单价
    stock       INT           NOT NULL,     -- 当前库存
    created_at  DATETIME      NOT NULL
);

CREATE TABLE orders (
    id           INT PRIMARY KEY,
    store_id     INT           NOT NULL,
    customer_id  INT           NOT NULL,
    order_status VARCHAR(16)   NOT NULL,    -- pending / paid / cancelled / refunded
    paid_amount  DECIMAL(12,2) NOT NULL,    -- 实付金额
    created_at   DATETIME      NOT NULL,
    FOREIGN KEY (store_id) REFERENCES stores(id),
    FOREIGN KEY (customer_id) REFERENCES customers(id)
);

CREATE TABLE order_items (
    id          INT PRIMARY KEY,
    order_id    INT           NOT NULL,
    product_id  INT           NOT NULL,
    qty         INT           NOT NULL,     -- 数量
    unit_price  DECIMAL(10,2) NOT NULL,     -- 成交单价
    FOREIGN KEY (order_id) REFERENCES orders(id),
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE INDEX idx_orders_store_created ON orders(store_id, created_at);
CREATE INDEX idx_orders_status ON orders(order_status);
CREATE INDEX idx_items_order ON order_items(order_id);
