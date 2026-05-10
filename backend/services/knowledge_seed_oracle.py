"""Oracle 知识库内置文档 - 含 RAC / DataGuard / RMAN / PDB"""

ORACLE_ARTICLES = [
    {
        "section_slug": "install",
        "title": "Oracle 19c 单实例安装（Linux）",
        "summary": "Oracle 19c 在 Linux 上的图形化/静默安装流程",
        "tags": "安装,Oracle,Linux,19c",
        "content": """# Oracle 19c 单实例安装（Linux）

## 系统要求

- OS: Oracle Linux 7/8, RHEL 7/8, CentOS 7/8
- 内存 >= 2GB（推荐 4GB+）
- 磁盘 >= 50GB
- SWAP >= RAM 或 RAM * 0.75（> 2GB 时）

## 系统配置

```bash
# 1. 关闭防火墙和 SELinux
systemctl stop firewalld
systemctl disable firewalld
setenforce 0
sed -i 's/SELINUX=enforcing/SELINUX=disabled/' /etc/selinux/config

# 2. 创建 Oracle 用户和组
groupadd oinstall
groupadd dba
groupadd oper
useradd -g oinstall -G dba,oper oracle
passwd oracle

# 3. 创建目录
mkdir -p /u01/app/oracle/product/19.3.0/dbhome_1
mkdir -p /u02/oradata
chown -R oracle:oinstall /u01 /u02
chmod -R 775 /u01 /u02

# 4. 内核参数
cat >> /etc/sysctl.conf << 'EOF'
fs.file-max = 6815744
kernel.shmall = 2097152
kernel.shmmax = 536870912
kernel.shmmni = 4096
kernel.sem = 250 32000 100 128
net.ipv4.ip_local_port_range = 9000 65500
net.core.rmem_default = 262144
net.core.rmem_max = 4194304
net.core.wmem_default = 262144
net.core.wmem_max = 1048576
EOF
sysctl -p

# 5. 用户限制
cat >> /etc/security/limits.conf << 'EOF'
oracle soft nproc 2047
oracle hard nproc 16384
oracle soft nofile 1024
oracle hard nofile 65536
EOF
```

## 静默安装

```bash
# 以 oracle 用户执行
su - oracle

# 解压安装包
cd /u01/app/oracle/product/19.3.0/dbhome_1
unzip /tmp/LINUX.X64_193000_db_home.zip

# 运行安装
./runInstaller -silent -responseFile /u01/app/oracle/product/19.3.0/dbhome_1/install/response/db_install.rsp \
  oracle.install.option=INSTALL_DB_SWONLY \
  ORACLE_HOSTNAME=oracle19c \
  UNIX_GROUP_NAME=oinstall \
  INVENTORY_LOCATION=/u01/app/oraInventory \
  ORACLE_BASE=/u01/app/oracle \
  ORACLE_HOME=/u01/app/oracle/product/19.3.0/dbhome_1 \
  oracle.install.db.InstallEdition=EE \
  oracle.install.db.OSDBA_GROUP=dba \
  oracle.install.db.OSOPER_GROUP=oper \
  oracle.install.db.OSBACKUPDBA_GROUP=dba \
  oracle.install.db.OSDGDBA_GROUP=dba \
  oracle.install.db.OSKMDBA_GROUP=dba \
  oracle.install.db.OSRACDBA_GROUP=dba \
  DECLINE_SECURITY_UPDATES=true
```

## 创建数据库（DBCA 静默）

```bash
dbca -silent -createDatabase \
  -templateName General_Purpose.dbc \
  -gdbname ORCL -sid ORCL \
  -responseFile NO_VALUE \
  -characterSet AL32UTF8 \
  -memoryPercentage 40 \
  -emConfiguration NONE \
  -sysPassword Sys@123456 \
  -systemPassword System@123456
```

## 环境变量

```bash
# ~/.bash_profile
export ORACLE_BASE=/u01/app/oracle
export ORACLE_HOME=/u01/app/oracle/product/19.3.0/dbhome_1
export ORACLE_SID=ORCL
export PATH=$ORACLE_HOME/bin:$PATH
export LD_LIBRARY_PATH=$ORACLE_HOME/lib:$LD_LIBRARY_PATH
```
""",
    },
    {
        "section_slug": "install",
        "title": "Oracle RAC 19c 双节点集群从0到1部署指南",
        "summary": "Oracle Real Application Clusters 完整安装步骤，含硬件规划、系统配置、Grid Infrastructure、ASM、RAC数据库",
        "tags": "安装,RAC,集群,Grid,ASM,Oracle19c",
        "content": """# Oracle RAC 19c 双节点集群从0到1部署指南

> 本文档覆盖 Oracle 19c RAC 双节点完整安装流程，适用于物理机或虚拟机环境。全文假设两个节点分别为 node1 和 node2，操作系统为 Oracle Linux 7.9 / RHEL 7.x。

---

## 一、硬件与拓扑规划

### 1.1 最低硬件要求（单节点）

| 资源 | 最低 | 推荐 |
|------|------|------|
| CPU | 4核 | 8核+ |
| 内存 | 8GB | 16GB+ |
| 磁盘 | 100GB | 200GB+ |
| 网络 | 2张网卡 | 3张网卡（推荐） |

### 1.2 网络规划（必须固定IP，均配置在 /etc/hosts）

```bash
# /etc/hosts — 两节点均需配置完全相同的内容

# Public 网络（节点管理）
192.168.1.11   node1   node1.example.com
192.168.1.12   node2   node2.example.com

# Private 网络（心跳/互联，禁用 ARP 转发优化）
10.0.0.11      node1-priv
10.0.0.12      node2-priv

# Virtual IP（故障转移时漂移）
192.168.1.21   node1-vip
192.168.1.22   node2-vip

# SCAN IP（客户端统一入口，3个）
192.168.1.101  racscan
192.168.1.102  racscan
192.168.1.103  racscan
```

> **重要**：SCAN IP 需要与 Public 网段在同一 VLAN，且 DNS 能解析 `racscan` 域名（或 hosts 中配置）。DNS 优先推荐。

### 1.3 共享存储规划（所有节点均可见）

| 用途 | 磁盘/分区 | 大小 | 冗余 |
|------|-----------|------|------|
| OCR/Voting (Grid) | /dev/sdb | 100GB | ASM Normal/High |
| DATA (数据文件) | /dev/sdc | 200GB | ASM Normal |
| FRA (快速恢复区) | /dev/sdd | 100GB | ASM Normal |

建议分区并打 ASM 标签：
```bash
# 在所有节点执行（以 root）
parted /dev/sdb mklabel gpt
parted /dev/sdb mkpart primary 0% 100%

# 安装并配置 ASMLib（所有节点均需执行）
yum install -y oracleasm-support
/usr/sbin/oracleasm configure -i   # 交互式：oracle 用户，asmadmin 组，y 启动
/usr/sbin/oracleasm init

# 标记磁盘（只需在一个节点执行，会自动扫描到其他节点）
oracleasm createdisk DATA1 /dev/sdb1
oracleasm createdisk FRA1   /dev/sdc1
oracleasm listdisks          # 验证
```

---

## 二、系统配置（两个节点均需执行）

### 2.1 关闭防火墙和 SELinux

```bash
# 关闭防火墙
systemctl stop firewalld
systemctl disable firewalld

# 关闭 SELinux
setenforce 0
sed -i 's/SELINUX=enforcing/SELINUX=disabled/' /etc/selinux/config

# 验证
getenforce   # 应输出 Disabled
```

### 2.2 配置 yum 源（Oracle Linux 直接用 DVD 源）

```bash
# RHEL/OL 7 用本地 DVD 源
mount /dev/sr0 /mnt
cat > /etc/yum.repos.d/local.repo << 'EOF'
[local]
name=Local
baseurl=file:///mnt
enabled=1
gpgcheck=0
EOF
yum clean all && yum makecache
```

### 2.3 安装依赖包（两个节点均需）

```bash
yum install -y \
  oracle-database-preinstall-19c \
  oracleasm-support \
  kmod-oracleasm \
  binutils \
  compat-libcap1 \
  compat-libstdc++-33 \
  elfutils-libelf \
  elfutils-libelf-devel \
  fontconfig \
  freetype \
  glibc \
  glibc-devel \
  ksh \
  libaio \
  libaio-devel \
  libX11 \
  libXau \
  libXi \
  libXtst \
  libstdc++ \
  libstdc++-devel \
  libxcb \
  libibverbs \
  librdmacm \
  libtool \
  libyaml \
  libnsl \
  make \
  policycoreutils \
  policycoreutils-python \
  smartmontools \
  sysstat \
  targetcli \
  python3 \
  python3-libs
```

### 2.4 内核参数配置

```bash
cat >> /etc/sysctl.conf << 'EOF'
# Oracle 19c RAC 所需内核参数
fs.file-max = 6815744
fs.aio-max-nr = 1048576
kernel.shmall = 2097152
kernel.shmmax = 4748364800          # 建议 >= 物理内存一半
kernel.shmmni = 4096
kernel.sem = 250 32000 100 128
net.ipv4.ip_local_port_range = 9000 65500
net.core.rmem_default = 262144
net.core.rmem_max = 4194304
net.core.wmem_default = 262144
net.core.wmem_max = 1048576
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
EOF

sysctl -p
```

### 2.5 用户资源限制

```bash
cat >> /etc/security/limits.conf << 'EOF'
oracle   soft   nofile   1024
oracle   hard   nofile   65536
oracle   soft   nproc    2047
oracle   hard   nproc    16384
oracle   soft   stack    10240
oracle   hard   stack    32768
oracle   soft   memlock  3145728
oracle   hard   memlock  3145728
grid     soft   nofile   1024
grid     hard   nofile   65536
grid     soft   nproc    2047
grid     hard   nproc    16384
EOF

cat >> /etc/pam.d/login << 'EOF'
session required /lib64/security/pam_limits.so
session required pam_limits.so
EOF
```

### 2.6 创建用户和组

```bash
# 两个节点均执行
groupadd -g 54321 oinstall
groupadd -g 54322 dba
groupadd -g 54323 oper
groupadd -g 54324 backupdba
groupadd -g 54325 dgdba
groupadd -g 54326 kmdba
groupadd -g 54327 asmdba
groupadd -g 54328 asmadmin
groupadd -g 54329 asmoper

useradd -u 54321 -g oinstall -G dba,oper,backupdba,dgdba,kmdba,asmdba grid
useradd -u 54322 -g oinstall -G dba,oper,backupdba,dgdba,kmdba,asmdba oracle

echo "grid:Grid@123"   | chpasswd
echo "oracle:Oracle@123" | chpasswd
```

### 2.7 创建 Grid 和 Oracle 目录

```bash
mkdir -p /u01/app/19.3.0/grid
mkdir -p /u01/app/grid
mkdir -p /u01/app/oracle
mkdir -p /u01/app/oracle/product/19.3.0/dbhome_1
mkdir -p /u01/app/oraInventory
chown -R grid:oinstall /u01
chown -R oracle:oinstall /u01/app/oracle
chmod -R 775 /u01
```

### 2.8 配置 SSH 等效性（两节点 oracle 和 grid 用户需互信）

```bash
# 以 grid 用户（节点1）
su - grid
ssh-keygen -t rsa -b 2048 -N '' -f ~/.ssh/id_rsa
cat ~/.ssh/id_rsa.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys

# 复制到节点2
ssh-copy-id grid@node2
ssh grid@node2 hostname   # 验证无需密码

# 以 oracle 用户（同样操作）
su - oracle
ssh-keygen -t rsa -b 2048 -N '' -f ~/.ssh/id_rsa
cat ~/.ssh/id_rsa.pub >> ~/.ssh/authorized_keys
ssh-copy-id oracle@node2
ssh oracle@node2 hostname
```

> **注意**：首次需手动输入密码确认 known_hosts，或使用 `ssh-copy-id` 自动推送。

---

## 三、NTP 时间同步与 DNS 配置（两节点均需）

### 3.0 配置 NTP（两节点）

```bash
# chrony 方式（OL7/RHEL7 推荐）
yum install -y chrony
cat >> /etc/chrony.conf << 'EOF'
server ntp.aliyun.com iburst
server ntp1.aliyun.com iburst
EOF
systemctl enable chronyd
systemctl restart chronyd
chronyc sources   # 验证同步

# 或 ntpd 方式
yum install -y ntp
systemctl enable ntpd
systemctl start ntpd
ntpq -p            # 验证
```

### 3.1 配置 DNS（可选但强烈推荐，SCAN 必需）

```bash
yum install -y bind bind-utils

# 编辑 /etc/named.conf
cat >> /etc/named.conf << 'EOF'
zone "example.com" IN {
    type master;
    file "example.com.zone";
    allow-update { 192.168.1.0/24; };
};
EOF

# 创建正向解析zone文件
cat > /var/named/example.com.zone << 'EOF'
$TTL 86400
@   IN  SOA  ns1.example.com. admin.example.com. (
        2024010101 ; Serial
        3600       ; Refresh
        1800       ; Retry
        604800     ; Expire
        86400 )    ; Minimum TTL
@       IN  NS    ns1.example.com.
ns1     IN  A     192.168.1.1
node1   IN  A     192.168.1.11
node2   IN  A     192.168.1.12
node1-vip  IN  A  192.168.1.21
node2-vip  IN  A  192.168.1.22
racscan IN  A     192.168.1.101
racscan IN  A     192.168.1.102
racscan IN  A     192.168.1.103
EOF

systemctl enable named
systemctl start named

# 配置 /etc/resolv.conf（所有节点）
echo "nameserver 192.168.1.1" >> /etc/resolv.conf

# 验证
nslookup racscan   # 应返回 3 个 IP
```

## 四、安装 Grid Infrastructure（节点1执行，root 操作）

### 4.0 运行 CVU 预检（安装前必须）

```bash
su - grid
export ORACLE_HOME=/u01/app/19.3.0/grid
export PATH=$ORACLE_HOME/bin:$PATH

# 完整集群预检
cluvfy stage -pre crsinst -n node1,node2 -verbose

# 关键检查项（必须全部 PASS）：
# ✅ Network integrity check
# ✅ Node reachability
# ✅ User equivalence
# ✅ ASM disk discovery
# ✅ Memory and CPU
# ✅ Network time protocol
```

### 4.1 上传并解压 Grid 安装包

```bash
# root 用户，解压到 grid home 目录
mkdir -p /u01/app/19.3.0/grid
chown grid:oinstall /u01/app/19.3.0/grid

su - grid
unzip -q LINUX.X64_193000_grid_home.zip -d /u01/app/19.3.0/grid
```

### 4.2 准备静默安装 response 文件

```bash
cat > /tmp/grid_install.rsp << 'EOF'
oracle.install.responseFileVersion=/oracle/install/rspfmt_giinstall_response_schema_v19.0.0
INVENTORY_LOCATION=/u01/app/oraInventory
oracle.install.option=CRS_CONFIG
ORACLE_BASE=/u01/app/oracle
oracle.install.asm.OSDBA=asmdba
oracle.install.asm.OSOPER=asmoper
oracle.install.asm.OSASM=asmadmin
oracle.install.crs.config.scanType=LOCAL_SCAN
oracle.install.crs.config.gpnp.name=node1
oracle.install.crs.config.clusterName=racdb
oracle.install.crs.config.clusterNodes=node1:node1-vip,node2:node2-vip
oracle.install.crs.config.networkInterfaceList=eth0:192.168.1.0:1,eth1:10.0.0.0:2
oracle.install.crs.config.publicSubnet=192.168.1.0
oracle.install.crs.config.privateSubnet=10.0.0.0
oracle.install.crs.config.gpnp.configureGNS=true
oracle.install.crs.config.gpnp.gnsSubDomain=
oracle.install.crs.config.gpnp.gnsVIPAddress=
oracle.install.asm.configureGIMR=false
oracle.install.asm.diskGroup.name=DATA
oracle.install.asm.diskGroup.redundancy=NORMAL
oracle.install.asm.diskGroup.AUSize=4
oracle.install.asm.diskGroup.disks=/dev/oracleasm/disks/DATA1
oracle.install.asm.diskGroup.quorumDisks=
oracle.install.asm.diskGroup.failureGroups=
oracle.install.asm.monitorPassword=Oracle@123
oracle.install.config.managementToolType=NONE
oracle.install.crs.config.automatedVirtualMachine=
oracle.install.crs.config.gpnp.configureGNS=true
DECLINE_SECURITY_UPDATES=true
EOF
```

### 4.3 执行 Grid 安装

```bash
# 以 grid 用户，节点1执行
cd /u01/app/19.3.0/grid
./gridSetup.sh -silent -responseFile /tmp/grid_install.rsp

# 安装过程中会提示以 root 用户执行两个脚本（分别两节点执行）
# 脚本路径通常为：
#   /u01/app/oraInventory/orainstRoot.sh
#   /u01/app/19.3.0/grid/root.sh
```

### 4.4 执行 root 脚本（两节点均需）

```bash
# 节点1（先执行）
/u01/app/oraInventory/orainstRoot.sh
/u01/app/19.3.0/grid/root.sh   # 提示输入 Voting Disk 位置 → /dev/oracleasm/disks/DATA1

# 节点2（后执行）
/u01/app/oraInventory/orainstRoot.sh
/u01/app/19.3.0/grid/root.sh
```

### 4.5 验证 Grid 安装成功

```bash
su - grid
# 设置环境变量
export ORACLE_HOME=/u01/app/19.3.0/grid
export PATH=$ORACLE_HOME/bin:$PATH

# 查看集群状态
crsctl check cluster -all
crsctl status resource -t
asmcmd lsdg

# 期望输出：所有节点 ONLINE，ASM 磁盘组 MOUNTED
```

---

## 五、创建 ASM 磁盘组

```bash
su - grid
export ORACLE_HOME=/u01/app/19.3.0/grid
export PATH=$ORACLE_HOME/bin:$PATH
export ORACLE_SID=+ASM1   # 节点1用 ASM1，节点2用 ASM2

# 连接 ASM
sqlplus / as sysasm

# 创建 DATA 磁盘组（已有 DATA1 磁盘）
SQL> CREATE DISKGROUP DATA NORMAL REDUNDANCY
  DISK '/dev/oracleasm/disks/DATA1'
  ATTRIBUTE 'au_size'='4M',
            'compatible.asm'='19.0',
            'compatible.rdbms'='19.0';

# 创建 FRA 磁盘组
SQL> CREATE DISKGROUP FRA NORMAL REDUNDANCY
  DISK '/dev/oracleasm/disks/FRA1'
  ATTRIBUTE 'au_size'='4M',
            'compatible.asm'='19.0',
            'compatible.rdbms'='19.0';

# 验证
SQL> SELECT name, state, type, total_mb, free_mb FROM v$asm_diskgroup;
```

---

## 六、安装 RAC 数据库软件

### 5.1 解压数据库安装包

```bash
su - oracle
mkdir -p /u01/app/oracle/product/19.3.0/dbhome_1
chown oracle:oinstall /u01/app/oracle/product/19.3.0/dbhome_1
unzip -q LINUX.X64_193000_db_home.zip -d /u01/app/oracle/product/19.3.0/dbhome_1
```

### 5.2 静默安装 response 文件

```bash
cat > /tmp/db_install.rsp << 'EOF'
oracle.install.responseFileVersion=/oracle/install/rspfmt_dbinstall_response_schema_v19.0.0
oracle.install.option=INSTALL_DB_SWONLY
ORACLE_BASE=/u01/app/oracle
ORACLE_HOME=/u01/app/oracle/product/19.3.0/dbhome_1
oracle.install.db.InstallEdition=EE
oracle.install.db.OSDBA_GROUP=dba
oracle.install.db.OSOPER_GROUP=oper
oracle.install.db.OSBACKUPDBA_GROUP=backupdba
oracle.install.db.OSDGDBA_GROUP=dgdba
oracle.install.db.OSKMDBA_GROUP=kmdba
oracle.install.db.OSRACDBA_GROUP=dba
oracle.install.db.CLUSTER_NODES=node1,node2
oracle.install.db.config.starterdb.type=GENERAL_PURPOSE
oracle.install.db.config.starterdb.globalDBName=ORCL
oracle.install.db.config.starterdb.SID=ORCL
oracle.install.db.config.starterdb.characterSet=AL32UTF8
oracle.install.db.config.starterdb.memoryLimit=4096
oracle.install.db.config.starterdb.password.SYS=Sys@123456
oracle.install.db.config.starterdb.password.SYSTEM=System@123456
DECLINE_SECURITY_UPDATES=true
EOF
```

### 5.3 执行安装

```bash
su - oracle
cd /u01/app/oracle/product/19.3.0/dbhome_1
./runInstaller -silent -responseFile /tmp/db_install.rsp

# 完成后提示执行 root.sh（两节点）
```

### 5.4 执行 root.sh（两节点）

```bash
# 节点1
/u01/app/oracle/product/19.3.0/dbhome_1/root.sh
# 节点2
/u01/app/oracle/product/19.3.0/dbhome_1/root.sh
```

---

## 七、使用 DBCA 创建 RAC 数据库

```bash
su - oracle
export ORACLE_HOME=/u01/app/oracle/product/19.3.0/dbhome_1
export PATH=$ORACLE_HOME/bin:$PATH

dbca -silent -createDatabase \
  -templateName General_Purpose.dbc \
  -gdbname ORCL \
  -sid ORCL \
  -racNodeNameList node1,node2 \
  -storageType ASM \
  -diskGroupName DATA \
  -datafileDestination +DATA \
  -characterSet AL32UTF8 \
  -nationalCharacterSet AL16UTF16 \
  -memoryTotalMB 4096 \
  -memoryPercentage 40 \
  -initParams fal_server=ORCL \
  -emConfiguration NONE \
  -sysPassword Sys@123456 \
  -systemPassword System@123456 \
  -oracleBase /u01/app/oracle \
  -cluster

# 静默创建约需 20~30 分钟，查看日志：
tail -f /u01/app/oracle/cfgtoollogs/dbca/orcl.log
```

---

## 八、部署后验证

### 7.1 集群整体状态

```bash
# grid 用户
crsctl check cluster -all
crsctl status resource -t
srvctl config database -d ORCL

# oracle 用户
srvctl status database -d ORCL           # 两实例均运行中
srvctl status instance -d ORCL -n node1   # 各实例单独检查
srvctl status instance -d ORCL -n node2

# ASM 磁盘组
asmcmd lsdg
```

### 7.2 数据库连接测试

```bash
# 以 SCAN IP 连接（推荐）
sqlplus system/System@123456@racscan:1521/ORCL

# 以 VIP 连接
sqlplus system/System@123456@node1-vip:1521/ORCL

# 查询实例信息
SELECT inst_id, instance_number, instance_name, host_name, status
FROM gv$instance ORDER BY inst_id;
```

### 7.3 常见故障排查

```bash
# OCR/Voting 问题
crsctl query css votedisk

# 资源启动失败
crsctl start resource <resource_name> -n node1

# 查看 alert log
cat /u01/app/oracle/diag/tnslsnr/*/alert/log.xml
cat /u01/app/grid/diag/asm/+asm/+ASM1/alert/alert*.xml
```

---

## 九、常用 RAC 运维命令速查

```bash
# === 集群控制 ===
crsctl start cluster -all       # 启动全部节点集群
crsctl stop cluster -all         # 停止全部节点集群
crsctl start crs                 # 开机自启（root）
crsctl disable crs               # 禁止开机自启

# === 资源管理 ===
srvctl start database -d ORCL
srvctl stop  database -d ORCL
srvctl start instance -d ORCL -i ORCL1
srvctl stop  instance -d ORCL -i ORCL1

# === 查看 ===
crsctl status resource -t        # 所有资源状态
crsctl check css                 # CSS 服务检查
srvctl config scan               # 查看 SCAN 配置
srvctl config vip -n node1        # 查看 VIP 配置

# === ASM ===
asmcmd lsdsk                      # 列出 ASM 磁盘
asmcmd lsdg                       # 列出磁盘组
asmcmd mount -a                   # 挂载所有磁盘组

# === TNS（客户端连接示例）===
ORCL_SCAN =
  (DESCRIPTION =
    (ADDRESS = (PROTOCOL = TCP)(HOST = 192.168.1.101)(PORT = 1521))
    (CONNECT_DATA =
      (SERVER = DEDICATED)
      (SERVICE_NAME = ORCL)
    )
  )
```

---

## 十、开机自启动配置

```bash
# root 用户配置 OCR 自动启动
# 编辑 /etc/oratab（oracle 用户创建）
orcl:/u01/app/oracle/product/19.3.0/dbhome_1:Y

# root 用户配置 srvctl 自启
su - oracle
echo "srvctl start database -d ORCL" >> ~/.bash_profile
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Oracle Data Guard 配置",
        "summary": "物理备库搭建、Switchover/Failover 操作",
        "tags": "管理维护,DataGuard,主从,灾备",
        "content": """# Oracle Data Guard 配置

## 架构说明

Data Guard 提供高可用和灾难恢复：
- **Primary**：主数据库，处理读写
- **Standby**：备数据库，同步主库数据
  - **物理备库**：块级复制，完全一致的副本
  - **逻辑备库**：SQL 级复制，可读写

## 主库配置

### 1. 启用强制日志

```sql
ALTER DATABASE FORCE LOGGING;
```

### 2. 配置 Standby Redo Log

```sql
-- 查看当前日志大小和组数
SELECT group#, bytes/1024/1024 AS mb FROM v$log;

-- 创建 Standby Redo Log（比主库多一组）
ALTER DATABASE ADD STANDBY LOGFILE GROUP 4 ('/u02/oradata/ORCL/standby04.log') SIZE 500M;
ALTER DATABASE ADD STANDBY LOGFILE GROUP 5 ('/u02/oradata/ORCL/standby05.log') SIZE 500M;
ALTER DATABASE ADD STANDBY LOGFILE GROUP 6 ('/u02/oradata/ORCL/standby06.log') SIZE 500M;
ALTER DATABASE ADD STANDBY LOGFILE GROUP 7 ('/u02/oradata/ORCL/standby07.log') SIZE 500M;
```

### 3. 配置参数

```sql
ALTER SYSTEM SET LOG_ARCHIVE_CONFIG='DG_CONFIG=(ORCL,ORCLDG)' SCOPE=BOTH;
ALTER SYSTEM SET LOG_ARCHIVE_DEST_1='LOCATION=/u02/arch VALID_FOR=(ALL_LOGFILES,ALL_ROLES) DB_UNIQUE_NAME=ORCL' SCOPE=SPFILE;
ALTER SYSTEM SET LOG_ARCHIVE_DEST_2='SERVICE=ORCLDG LGWR ASYNC VALID_FOR=(ONLINE_LOGFILES,PRIMARY_ROLE) DB_UNIQUE_NAME=ORCLDG' SCOPE=BOTH;
ALTER SYSTEM SET FAL_SERVER='ORCLDG' SCOPE=BOTH;
ALTER SYSTEM SET FAL_CLIENT='ORCL' SCOPE=BOTH;
ALTER SYSTEM SET DB_FILE_NAME_CONVERT='/u02/oradata/ORCLDG','/u02/oradata/ORCL' SCOPE=SPFILE;
ALTER SYSTEM SET LOG_FILE_NAME_CONVERT='/u02/oradata/ORCLDG','/u02/oradata/ORCL' SCOPE=SPFILE;
ALTER SYSTEM SET STANDBY_FILE_MANAGEMENT=AUTO SCOPE=BOTH;
```

### 4. 创建备库密码文件

```bash
# 主库复制密码文件到备库
scp $ORACLE_HOME/dbs/orapwORCL oracle@standby-host:$ORACLE_HOME/dbs/orapwORCLDG
```

### 5. 创建备库参数文件

```sql
-- 主库创建 pfile
CREATE PFILE='/tmp/initORCLDG.ora' FROM SPFILE;

-- 修改后复制到备库
-- 修改 db_unique_name、instance_name 等
```

### 6. 备库启动到 MOUNT 并恢复

```bash
# 备库执行
sqlplus / as sysdba
STARTUP NOMOUNT;
ALTER DATABASE MOUNT STANDBY DATABASE;
ALTER DATABASE RECOVER MANAGED STANDBY DATABASE DISCONNECT FROM SESSION;
```

## 查看同步状态

```sql
-- 主库查看归档发送状态
SELECT dest_name, status, error FROM v$archive_dest WHERE dest_id <= 2;

-- 备库查看应用状态
SELECT process, status, thread#, sequence#, block# FROM v$managed_standby;

-- 查看同步延迟
SELECT name, value, unit, time_computed FROM v$dataguard_stats WHERE name LIKE '%lag%';
```

## Switchover（计划内切换）

```sql
-- 1. 主库切换为备库
ALTER DATABASE COMMIT TO SWITCHOVER TO PHYSICAL STANDBY WITH SESSION SHUTDOWN;
SHUTDOWN ABORT;
STARTUP MOUNT;
ALTER DATABASE RECOVER MANAGED STANDBY DATABASE DISCONNECT FROM SESSION;

-- 2. 原备库切换为主库
ALTER DATABASE COMMIT TO SWITCHOVER TO PRIMARY;
ALTER DATABASE OPEN;
```

## Failover（故障切换）

```sql
-- 备库执行（数据可能丢失）
ALTER DATABASE RECOVER MANAGED STANDBY DATABASE FINISH FORCE;
ALTER DATABASE COMMIT TO SWITCHOVER TO PRIMARY;
ALTER DATABASE OPEN;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Oracle RMAN 备份与恢复",
        "summary": "RMAN 全量/增量备份、表空间恢复、不完全恢复",
        "tags": "管理维护,RMAN,备份,恢复",
        "content": """# Oracle RMAN 备份与恢复

## 连接到 RMAN

```bash
# 本地连接
rman target /

# 远程连接
rman target sys/Sys@123456@ORCL

# 连接到 catalog（推荐）
rman target / catalog rman/Rman@123456@CATALOG
```

## 全库备份

```bash
# 完整备份（数据库 + 控制文件 + SPFILE + 归档日志）
RMAN> BACKUP DATABASE PLUS ARCHIVELOG DELETE INPUT;

# 压缩备份
RMAN> BACKUP AS COMPRESSED BACKUPSET DATABASE PLUS ARCHIVELOG;

# 备份到指定位置
RMAN> BACKUP DATABASE FORMAT '/backup/oracle/%U';
```

## 增量备份

```bash
# 0 级备份（基准备份）
RMAN> BACKUP INCREMENTAL LEVEL 0 DATABASE;

# 1 级增量备份
RMAN> BACKUP INCREMENTAL LEVEL 1 DATABASE;

# 累积增量备份
RMAN> BACKUP INCREMENTAL LEVEL 1 CUMULATIVE DATABASE;
```

## 特定对象备份

```bash
# 备份表空间
RMAN> BACKUP TABLESPACE users, example;

# 备份数据文件
RMAN> BACKUP DATAFILE 1, 2, 3;

# 备份控制文件
RMAN> BACKUP CURRENT CONTROLFILE;

# 备份 SPFILE
RMAN> BACKUP SPFILE;

# 备份归档日志
RMAN> BACKUP ARCHIVELOG ALL DELETE INPUT;
```

## 备份策略脚本

```bash
#!/bin/bash
# /backup/scripts/rman_backup.sh
export ORACLE_SID=ORCL
export ORACLE_HOME=/u01/app/oracle/product/19.3.0/dbhome_1
export PATH=$ORACLE_HOME/bin:$PATH

rman target / << EOF
RUN {
  ALLOCATE CHANNEL c1 DEVICE TYPE DISK FORMAT '/backup/oracle/%U';
  BACKUP INCREMENTAL LEVEL 0 DATABASE PLUS ARCHIVELOG DELETE INPUT;
  BACKUP CURRENT CONTROLFILE;
  BACKUP SPFILE;
  RELEASE CHANNEL c1;
}
EOF
```

## 完全恢复

```bash
# 数据库关闭状态下恢复
RMAN> STARTUP MOUNT;
RMAN> RESTORE DATABASE;
RMAN> RECOVER DATABASE;
RMAN> ALTER DATABASE OPEN;
```

## 表空间恢复

```bash
# 表空间离线恢复
RMAN> SQL 'ALTER TABLESPACE users OFFLINE IMMEDIATE';
RMAN> RESTORE TABLESPACE users;
RMAN> RECOVER TABLESPACE users;
RMAN> SQL 'ALTER TABLESPACE users ONLINE';
```

## 不完全恢复（基于时间点）

```bash
RMAN> STARTUP MOUNT;
RMAN> RUN {
  SET UNTIL TIME "TO_DATE('2024-01-15 10:00:00','YYYY-MM-DD HH24:MI:SS')";
  RESTORE DATABASE;
  RECOVER DATABASE;
  ALTER DATABASE OPEN RESETLOGS;
}
```

## 查看备份信息

```bash
# 查看所有备份
RMAN> LIST BACKUP;

# 查看备份摘要
RMAN> LIST BACKUP SUMMARY;

# 查看过期备份
RMAN> REPORT OBSOLETE;

# 删除过期备份
RMAN> DELETE OBSOLETE;

# 删除指定备份
RMAN> DELETE BACKUPSET 1;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Oracle PDB 管理",
        "summary": "多租户架构下的 PDB 创建、克隆、拔插、迁移",
        "tags": "管理维护,PDB,多租户,CDB",
        "content": """# Oracle PDB 管理

## 多租户架构概述

Oracle 12c+ 引入多租户架构：
- **CDB（Container Database）**：根容器，包含 Oracle 提供的元数据
- **PDB（Pluggable Database）**：可插拔数据库，用户数据所在
- **PDB$SEED**：种子 PDB，用于创建新 PDB 的模板

```sql
-- 查看 CDB 结构
SHOW CON_NAME;
SELECT name, open_mode FROM v$pdbs;
```

## 创建 PDB

```sql
-- 从 PDB$SEED 创建
CREATE PLUGGABLE DATABASE pdb1 ADMIN USER pdbadmin IDENTIFIED BY Pdb@123456
  FILE_NAME_CONVERT=('/u02/oradata/ORCL/pdbseed','/u02/oradata/ORCL/pdb1');

-- 打开 PDB
ALTER PLUGGABLE DATABASE pdb1 OPEN;

-- 保存状态（自动打开）
ALTER PLUGGABLE DATABASE pdb1 SAVE STATE;
```

## 克隆 PDB

```sql
-- 本地克隆（源 PDB 需只读或关闭）
ALTER PLUGGABLE DATABASE pdb1 CLOSE;
CREATE PLUGGABLE DATABASE pdb2 FROM pdb1
  FILE_NAME_CONVERT=('/u02/oradata/ORCL/pdb1','/u02/oradata/ORCL/pdb2');
ALTER PLUGGABLE DATABASE pdb1 OPEN;
ALTER PLUGGABLE DATABASE pdb2 OPEN;

-- 热克隆（Oracle 12.2+）
CREATE PLUGGABLE DATABASE pdb2 FROM pdb1
  FILE_NAME_CONVERT=('/u02/oradata/ORCL/pdb1','/u02/oradata/ORCL/pdb2')
  NO DATA;  -- 仅结构
```

## 拔插 PDB（Unplug/Plug）

```sql
-- 拔出 PDB
ALTER PLUGGABLE DATABASE pdb1 CLOSE;
ALTER PLUGGABLE DATABASE pdb1 UNPLUG INTO '/backup/pdb1.xml';
DROP PLUGGABLE DATABASE pdb1 KEEP DATAFILES;

-- 插入 PDB
CREATE PLUGGABLE DATABASE pdb1 USING '/backup/pdb1.xml'
  FILE_NAME_CONVERT=('/u02/oradata/ORCL/pdb1','/u02/oradata/ORCL/pdb1_new');
ALTER PLUGGABLE DATABASE pdb1 OPEN;
```

## PDB 之间切换

```sql
-- 切换到 PDB
ALTER SESSION SET CONTAINER = pdb1;

-- 切换回 CDB$ROOT
ALTER SESSION SET CONTAINER = CDB$ROOT;

-- 查看当前容器
SHOW CON_NAME;
SELECT SYS_CONTEXT('USERENV', 'CON_NAME') FROM DUAL;
```

## PDB 备份与恢复

```bash
# 连接到 CDB 备份特定 PDB
rman target /
RMAN> BACKUP PLUGGABLE DATABASE pdb1;

# 恢复 PDB
RMAN> ALTER PLUGGABLE DATABASE pdb1 CLOSE;
RMAN> RESTORE PLUGGABLE DATABASE pdb1;
RMAN> RECOVER PLUGGABLE DATABASE pdb1;
RMAN> ALTER PLUGGABLE DATABASE pdb1 OPEN;
```

## 常用 PDB 管理 SQL

```sql
-- 查看所有 PDB
SELECT pdb_id, pdb_name, status, open_mode FROM dba_pdbs;

-- 查看 PDB 大小
SELECT con_id, tablespace_name, ROUND(SUM(bytes)/1024/1024/1024, 2) AS gb
FROM cdb_segments
GROUP BY con_id, tablespace_name;

-- 启动/关闭所有 PDB
ALTER PLUGGABLE DATABASE ALL OPEN;
ALTER PLUGGABLE DATABASE ALL CLOSE IMMEDIATE;

-- 删除 PDB（含数据文件）
DROP PLUGGABLE DATABASE pdb1 INCLUDING DATAFILES;
```
""",
    },
    {
        "section_slug": "sql",
        "title": "Oracle 常用运维 SQL",
        "summary": "表空间、锁等待、执行计划、AWR 报告等高频 SQL",
        "tags": "常用SQL,表空间,锁,AWR,执行计划",
        "content": """# Oracle 常用运维 SQL

## 数据库基本信息

```sql
-- 版本信息
SELECT * FROM v$version;

-- 数据库状态
SELECT name, open_mode, log_mode, database_role FROM v$database;

-- 实例启动时间
SELECT instance_name, startup_time, status FROM v$instance;

-- 数据文件
SELECT file_name, tablespace_name, bytes/1024/1024 AS mb FROM dba_data_files;
```

## 表空间管理

```sql
-- 查看表空间使用率
SELECT
  d.tablespace_name,
  ROUND(d.total_mb, 2) AS total_mb,
  ROUND(NVL(f.free_mb, 0), 2) AS free_mb,
  ROUND((d.total_mb - NVL(f.free_mb, 0)) / d.total_mb * 100, 2) AS used_pct
FROM (
  SELECT tablespace_name, SUM(bytes)/1024/1024 AS total_mb
  FROM dba_data_files GROUP BY tablespace_name
) d
LEFT JOIN (
  SELECT tablespace_name, SUM(bytes)/1024/1024 AS free_mb
  FROM dba_free_space GROUP BY tablespace_name
) f ON d.tablespace_name = f.tablespace_name
ORDER BY used_pct DESC;

-- 扩展表空间
ALTER TABLESPACE users ADD DATAFILE '/u02/oradata/ORCL/users02.dbf' SIZE 1G AUTOEXTEND ON NEXT 100M MAXSIZE 10G;
```

## 锁与等待

```sql
-- 查看锁等待
SELECT
  s1.username AS blocking_user,
  s1.sid AS blocking_sid,
  s2.username AS waiting_user,
  s2.sid AS waiting_sid,
  lo.object_id,
  do.object_name,
  sw.event
FROM v$lock l1
JOIN v$session s1 ON l1.sid = s1.sid
JOIN v$lock l2 ON l1.id1 = l2.id1 AND l1.id2 = l2.id2 AND l1.request = 0 AND l2.lmode = 0
JOIN v$session s2 ON l2.sid = s2.sid
JOIN v$session_wait sw ON s2.sid = sw.sid
LEFT JOIN dba_objects do ON l1.id1 = do.object_id
WHERE s1.sid != s2.sid;

-- 杀掉会话
ALTER SYSTEM KILL SESSION 'sid,serial#' IMMEDIATE;
```

## 执行计划分析

```sql
-- 查看执行计划
EXPLAIN PLAN FOR SELECT * FROM employees WHERE department_id = 10;
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY);

-- 查看实际执行计划（含统计信息）
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'ALLSTATS LAST'));

-- 查看 SQL 执行历史
SELECT sql_id, sql_text, executions, elapsed_time/1000000 AS elapsed_sec
FROM v$sql
WHERE sql_text LIKE '%employees%'
ORDER BY elapsed_time DESC;
```

## AWR 报告

```sql
-- 生成 AWR 报告
@?/rdbms/admin/awrrpt.sql

-- 查看快照
SELECT snap_id, begin_interval_time, end_interval_time
FROM dba_hist_snapshot
ORDER BY snap_id DESC;

-- 查看 Top SQL（AWR）
SELECT sql_id, sql_text, executions, elapsed_time_total/1000000 AS total_sec
FROM dba_hist_sqlstat s
JOIN dba_hist_sqltext t ON s.sql_id = t.sql_id
WHERE snap_id BETWEEN 100 AND 110
ORDER BY elapsed_time_total DESC;
```

## 会话与连接

```sql
-- 当前会话
SELECT sid, serial#, username, program, machine, status, logon_time
FROM v$session WHERE type = 'USER';

-- 活跃会话
SELECT sid, serial#, username, sql_id, event, state, wait_time
FROM v$session WHERE status = 'ACTIVE' AND type = 'USER';

-- 查看长事务
SELECT s.sid, s.serial#, s.username, t.start_time,
  ROUND(t.used_ublk * 8192 / 1024 / 1024, 2) AS undo_mb
FROM v$transaction t
JOIN v$session s ON t.ses_addr = s.saddr
ORDER BY t.start_time;
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "Oracle 日常巡检手册",
        "summary": "Oracle 生产环境每日/每周巡检项目与自动化脚本",
        "tags": "监控巡检,AWR,表空间,锁,归档",
        "content": """# Oracle 日常巡检手册

## 每日巡检

### 1. 数据库状态

```sql
SELECT name, open_mode, log_mode, database_role, switchover_status
FROM v$database;
-- open_mode: READ WRITE 为正常
-- log_mode: ARCHIVELOG 为正常（生产环境必须）
```

### 2. 实例状态

```sql
SELECT instance_name, host_name, version, startup_time, status
FROM v$instance;
-- status: OPEN 为正常
```

### 3. 表空间使用率

```sql
SELECT
  d.tablespace_name,
  ROUND((d.total_mb - NVL(f.free_mb, 0)) / d.total_mb * 100, 2) AS used_pct
FROM (
  SELECT tablespace_name, SUM(bytes)/1024/1024 AS total_mb
  FROM dba_data_files GROUP BY tablespace_name
) d
LEFT JOIN (
  SELECT tablespace_name, SUM(bytes)/1024/1024 AS free_mb
  FROM dba_free_space GROUP BY tablespace_name
) f ON d.tablespace_name = f.tablespace_name
ORDER BY used_pct DESC;
-- used_pct > 85% 需关注，> 95% 需立即扩容
```

### 4. 锁等待

```sql
SELECT COUNT(*) AS lock_waits FROM v$lock WHERE request > 0;
-- > 0 需立即排查
```

### 5. 归档日志空间

```sql
-- 查看归档目的地状态
SELECT dest_name, status, error FROM v$archive_dest WHERE dest_id <= 2;

-- 查看归档产生速率
SELECT TRUNC(completion_time), COUNT(*) AS arch_count
FROM v$archived_log
WHERE completion_time > SYSDATE - 7
GROUP BY TRUNC(completion_time)
ORDER BY 1 DESC;
```

### 6. 活跃会话数

```sql
SELECT COUNT(*) AS active_sessions
FROM v$session WHERE status = 'ACTIVE' AND type = 'USER';
-- 与 max_sessions 对比
```

## 每周巡检

### AWR 报告分析

```bash
# 生成最近一周的 AWR 报告
sqlplus / as sysdba << EOF
@?/rdbms/admin/awrrpt.sql
html
1
$(sqlplus -s / as sysdba << 'SQL'
SET PAGES 0 FEEDBACK OFF VERIFY OFF HEADING OFF ECHO OFF
SELECT MIN(snap_id) FROM dba_hist_snapshot WHERE begin_interval_time > SYSDATE - 7;
SQL
)
$(sqlplus -s / as sysdba << 'SQL'
SET PAGES 0 FEEDBACK OFF VERIFY OFF HEADING OFF ECHO OFF
SELECT MAX(snap_id) FROM dba_hist_snapshot;
SQL
)
EOF
```

### 无效对象检查

```sql
SELECT owner, object_name, object_type, status
FROM dba_objects
WHERE status != 'VALID'
  AND owner NOT IN ('SYS', 'SYSTEM', 'PUBLIC')
ORDER BY owner, object_type;
-- 应尽可能为 0
```

### 统计信息检查

```sql
-- 查看未收集统计信息的表
SELECT owner, table_name, num_rows, last_analyzed
FROM dba_tables
WHERE last_analyzed IS NULL
  AND owner NOT IN ('SYS', 'SYSTEM', 'PUBLIC')
  AND num_rows > 1000;
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 表空间使用率 | > 85% | > 95% |
| 锁等待数 | > 5 | > 20 |
| 活跃会话数 | > 500 | > 800 |
| 归档失败 | 1次 | 3次+ |
| 无效对象 | > 10 | > 50 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]
